"""Безопасная конвертация старых `.doc` (OLE2) в PDF через headless LibreOffice."""
from __future__ import annotations

import logging
import os
import re
import shutil
import signal
import subprocess
import time
import uuid
from pathlib import Path

from ..redis_client import get_sync_redis

logger = logging.getLogger(__name__)

DOC_CONV_ATTEMPTS_PREFIX = "doc_conv_attempts:"
DOC_CONV_ATTEMPTS_TTL = 3600
DOC_CONV_MAX_ATTEMPTS = 2
DEFAULT_DOC_CONV_TIMEOUT = 45
DEFAULT_DOC_CONV_MAX_RSS_MIB = 480
_WATCHDOG_POLL_SEC = 0.5
_VM_RSS_RE = re.compile(r"^VmRSS:\s*(\d+)\s*kB", re.MULTILINE)
_INCR_DOC_ATTEMPTS_LUA = (
    "local v = redis.call('incr', KEYS[1]) "
    "if v == 1 then redis.call('expire', KEYS[1], tonumber(ARGV[1])) end "
    "return v"
)


class DocConversionError(RuntimeError):
    """Базовая ошибка конвертации `.doc` → `.pdf`."""


class DocConversionAttemptsExceeded(DocConversionError):
    """Превышен лимит попыток конвертации `.doc` (`doc_conv_attempts:{file_id}`)."""


class DocConversionOomOrTimeout(DocConversionError):
    """Превышен таймаут или лимит физической памяти (VmRSS) при запуске `soffice`."""


def purge_orphaned_lo_temps(tmp_root: str | Path = "/tmp") -> int:
    """Удаляет осиротевшие `/tmp/lo_*` (профили, входные и выходные каталоги LibreOffice)."""
    root = Path(tmp_root)
    if not root.is_dir():
        return 0
    removed = 0
    for entry in root.glob("lo_*"):
        try:
            if entry.is_dir() and not entry.is_symlink():
                shutil.rmtree(entry, ignore_errors=True)
            else:
                entry.unlink(missing_ok=True)
            removed += 1
        except OSError as exc:
            logger.debug("doc_convert: не удалось удалить %s: %s", entry, exc)
    return removed


def _sum_pgid_rss_kib(pgid: int, *, proc_root: str | Path = "/proc") -> int:
    """Суммирует `VmRSS` (KiB) всех процессов группы `pgid` по `/proc/<pid>/{stat,status}`."""
    root = Path(proc_root)
    if not root.is_dir():
        return 0
    total_kib = 0
    try:
        entries = list(root.iterdir())
    except OSError:
        return 0
    for entry in entries:
        if not entry.name.isdigit():
            continue
        try:
            stat_text = (entry / "stat").read_text(encoding="utf-8", errors="ignore")
            rparen = stat_text.rfind(")")
            if rparen < 0:
                continue
            fields = stat_text[rparen + 2 :].split()
            if len(fields) < 3:
                continue
            proc_pgid = int(fields[2])
            if proc_pgid != pgid:
                continue
            status_text = (entry / "status").read_text(encoding="utf-8", errors="ignore")
            match = _VM_RSS_RE.search(status_text)
            if match:
                total_kib += int(match.group(1))
        except (OSError, ValueError):
            continue
    return total_kib


def _kill_process_group(pgid: int, proc: subprocess.Popen[bytes]) -> None:
    """Убивает всю группу процессов `soffice` (`SIGKILL`)."""
    try:
        if hasattr(os, "killpg"):
            os.killpg(pgid, signal.SIGKILL)
        else:
            proc.kill()
    except ProcessLookupError:
        pass
    except Exception as exc:  # noqa: BLE001
        logger.debug("doc_convert: killpg(%s) ошибка: %s", pgid, exc)
    try:
        proc.wait(timeout=3)
    except Exception:  # noqa: BLE001
        pass


def _increment_doc_attempts(file_id: int) -> None:
    """Атомарно инкрементирует `doc_conv_attempts:{file_id}` с TTL ДО запуска процесса."""
    if int(file_id or 0) <= 0:
        return
    key = f"{DOC_CONV_ATTEMPTS_PREFIX}{int(file_id)}"
    try:
        redis_cli = get_sync_redis()
        if callable(getattr(redis_cli, "eval", None)):
            attempts = int(
                redis_cli.eval(_INCR_DOC_ATTEMPTS_LUA, 1, key, int(DOC_CONV_ATTEMPTS_TTL))
                or 0
            )
        else:
            attempts = int(redis_cli.incr(key))
            if attempts == 1:
                redis_cli.expire(key, DOC_CONV_ATTEMPTS_TTL)
    except Exception as exc:  # noqa: BLE001 — при недоступности Redis разрешаем попытку
        logger.warning("doc_convert: Redis недоступен для %s (%s)", key, exc)
        return
    if attempts > DOC_CONV_MAX_ATTEMPTS:
        raise DocConversionAttemptsExceeded(
            f"Превышен лимит попыток конвертации .doc для file_id={file_id} ({attempts - 1}/{DOC_CONV_MAX_ATTEMPTS})"
        )


def _reset_doc_attempts(file_id: int) -> None:
    """Сбрасывает счётчик попыток после успешной конвертации `.doc`."""
    if int(file_id or 0) <= 0:
        return
    key = f"{DOC_CONV_ATTEMPTS_PREFIX}{int(file_id)}"
    try:
        redis_cli = get_sync_redis()
        if callable(getattr(redis_cli, "delete", None)):
            redis_cli.delete(key)
    except Exception as exc:  # noqa: BLE001
        logger.debug("doc_convert: не удалось сбросить счётчик %s: %s", key, exc)


def convert_legacy_doc_to_pdf(
    doc_bytes: bytes,
    *,
    file_id: int,
    timeout_sec: int = DEFAULT_DOC_CONV_TIMEOUT,
    max_rss_mib: int = DEFAULT_DOC_CONV_MAX_RSS_MIB,
) -> bytes:
    """Конвертирует `.doc` в PDF через `soffice --headless` с parent RSS/timeout watchdog.

    НЕ использует `preexec_fn` и `RLIMIT_AS` (несовместимо с `soffice.bin` VSZ 800-1500 MiB).
    """
    if not doc_bytes:
        raise DocConversionError("Пустой .doc файл")

    soffice_bin = shutil.which("soffice") or shutil.which("libreoffice")
    if not soffice_bin:
        raise DocConversionError("Бинарник soffice/libreoffice не найден в системе")

    _increment_doc_attempts(file_id)

    uid = uuid.uuid4().hex
    tmp_root = Path("/tmp")
    prof_dir = tmp_root / f"lo_prof_{uid}"
    out_dir = tmp_root / f"lo_out_{uid}"
    lo_tmp = tmp_root / f"lo_tmp_{uid}"
    lo_xdg = lo_tmp / "xdg"
    in_path = tmp_root / f"lo_in_{uid}.doc"
    cache_dir = tmp_root / ".cache"

    proc: subprocess.Popen[bytes] | None = None
    pgid: int | None = None
    stdout_log = prof_dir / "soffice_stdout.log"
    stderr_log = prof_dir / "soffice_stderr.log"
    stdout_fh = None
    stderr_fh = None
    try:
        prof_dir.mkdir(parents=True, exist_ok=True)
        out_dir.mkdir(parents=True, exist_ok=True)
        lo_xdg.mkdir(parents=True, exist_ok=True)
        cache_dir.mkdir(parents=True, exist_ok=True)
        in_path.write_bytes(doc_bytes)

        env = os.environ.copy()
        env["HOME"] = str(tmp_root)
        env["XDG_CACHE_HOME"] = str(cache_dir)
        env["TMPDIR"] = str(lo_tmp)
        env["XDG_CONFIG_HOME"] = f"{lo_tmp}/xdg"

        cmd = [
            soffice_bin,
            "--headless",
            "--nologo",
            "--nodefault",
            "--nofirststartwizard",
            "--norestore",
            f"-env:UserInstallation=file://{prof_dir}",
            "--convert-to",
            "pdf",
            "--outdir",
            str(out_dir),
            str(in_path),
        ]
        stdout_fh = open(stdout_log, "wb")
        stderr_fh = open(stderr_log, "wb")
        proc = subprocess.Popen(
            cmd,
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=stdout_fh,
            stderr=stderr_fh,
            start_new_session=True,
        )
        try:
            pgid = os.getpgid(proc.pid) if hasattr(os, "getpgid") else proc.pid
        except OSError:
            pgid = proc.pid

        started = time.monotonic()
        deadline = started + max(1, int(timeout_sec))
        max_rss_kib_limit = max(1, int(max_rss_mib)) * 1024
        max_rss_kib = max(_sum_pgid_rss_kib(pgid), 0)

        while True:
            rc = proc.poll()
            if rc is not None:
                break
            rss_kib = _sum_pgid_rss_kib(pgid)
            if rss_kib > max_rss_kib:
                max_rss_kib = rss_kib
            if rss_kib > max_rss_kib_limit:
                raise DocConversionOomOrTimeout(
                    f"LibreOffice превысил лимит VmRSS ({rss_kib // 1024} MiB > {max_rss_mib} MiB)"
                )
            if time.monotonic() >= deadline:
                raise DocConversionOomOrTimeout(
                    f"LibreOffice превысил таймаут {timeout_sec}s"
                )
            time.sleep(_WATCHDOG_POLL_SEC)

        for fh in (stdout_fh, stderr_fh):
            try:
                fh.close()
            except OSError:
                pass
        stdout_fh = stderr_fh = None

        if rc != 0:
            err_tail = ""
            for log_p in (stderr_log, stdout_log):
                if log_p.is_file():
                    raw_log = log_p.read_bytes()[-2048:]
                    if raw_log:
                        err_tail = raw_log.decode("utf-8", errors="ignore").strip()[-300:]
                        break
            raise DocConversionError(f"soffice завершился с кодом {rc}: {err_tail}")

        out_pdf = out_dir / f"lo_in_{uid}.pdf"
        if not out_pdf.is_file():
            out_pdf = next(out_dir.glob("*.pdf"), out_pdf)
        if not out_pdf.is_file():
            raise DocConversionError("soffice не создал выходной PDF")

        pdf_bytes = out_pdf.read_bytes()
        if not pdf_bytes.startswith(b"%PDF"):
            raise DocConversionError("Выходной файл soffice не является валидным PDF")
        _reset_doc_attempts(file_id)
        duration_ms = int((time.monotonic() - started) * 1000)
        logger.info(
            "doc_convert: ok file_id=%s rss_mb=%.1f duration_ms=%d",
            file_id,
            max_rss_kib / 1024.0,
            duration_ms,
        )
        return pdf_bytes
    except subprocess.TimeoutExpired as exc:
        raise DocConversionOomOrTimeout(f"LibreOffice timeout: {exc}") from exc
    except (subprocess.SubprocessError, OSError) as exc:
        raise DocConversionError(f"Ошибка запуска soffice: {exc}") from exc
    finally:
        for fh in (stdout_fh, stderr_fh):
            if fh is not None:
                try:
                    fh.close()
                except OSError:
                    pass
        if proc is not None and pgid is not None:
            _kill_process_group(pgid, proc)
        for path_obj in (in_path, out_dir, prof_dir, lo_tmp):
            try:
                if path_obj.is_dir() and not path_obj.is_symlink():
                    shutil.rmtree(path_obj, ignore_errors=True)
                else:
                    path_obj.unlink(missing_ok=True)
            except OSError:
                pass


__all__ = [
    "DEFAULT_DOC_CONV_MAX_RSS_MIB",
    "DEFAULT_DOC_CONV_TIMEOUT",
    "DOC_CONV_ATTEMPTS_PREFIX",
    "DOC_CONV_ATTEMPTS_TTL",
    "DOC_CONV_MAX_ATTEMPTS",
    "DocConversionAttemptsExceeded",
    "DocConversionError",
    "DocConversionOomOrTimeout",
    "convert_legacy_doc_to_pdf",
    "purge_orphaned_lo_temps",
]
