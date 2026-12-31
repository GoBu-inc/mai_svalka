"""Блокировки фоновых прогонов scraper.

Ночной оркестратор (`python -m scraper overnight`) пишет свой PID в
`/tmp/overnight.lock`. Планировщик в это время не делает обходов и не вызывает LLM —
это гарантирует строго один поток к LLM (DeepSeek)
и отсутствие двойного обхода одних и тех же сайтов.

Файл блокировки лежит ВНЕ репозитория (`/tmp`), в git ничего не попадает.
"""
from __future__ import annotations

import os
import sys
import threading
import time
from pathlib import Path

try:  # POSIX (контейнер Linux): настоящий flock, снимается ядром при падении процесса.
    import fcntl  # type: ignore
except ImportError:  # pragma: no cover — Windows-фолбэк для локальной разработки
    fcntl = None  # type: ignore

try:  # Windows-фолбэк: блокировка байта через msvcrt.
    import msvcrt  # type: ignore
except ImportError:  # pragma: no cover
    msvcrt = None  # type: ignore

DEFAULT_LOCK_PATH = "/tmp/overnight.lock"

#: Корень `scraper/` (в контейнере — `/app`): рядом лежат `seed/` и `.state/`.
SCRAPER_ROOT = Path(__file__).resolve().parents[2]


def state_dir() -> Path:
    """Каталог состояния scraper (`SCRAPER_STATE_DIR` или `<repo>/scraper/.state`)."""
    raw = str(os.getenv("SCRAPER_STATE_DIR") or "").strip()
    return Path(raw) if raw else SCRAPER_ROOT / ".state"


def default_telegram_lock_path() -> Path:
    return state_dir() / "telegram.lock"


def default_pipeline_lock_path() -> Path:
    return state_dir() / "pipeline.lock"


def default_github_lock_path() -> Path:
    return state_dir() / "github.lock"


def default_web_lock_path() -> Path:
    return state_dir() / "web.lock"


def default_maintenance_lock_path() -> Path:
    return state_dir() / "maintenance.lock"


#: Реестр удерживаемых в этом процессе reentrant-локов: ключ — `(resolved_path, thread_id)`.
#: Значение — `(owner_lock, refcount)` для честной вложенности в пределах потока.
_HELD: dict[tuple[str, int], tuple["FileLock", int]] = {}
_REGISTRY_LOCK = threading.Lock()


class FileLock:
    """Межпроцессный файловый lock (`flock` в `/app/.state`).

    * `reentrant=True` — повторный захват тем же процессом не блокирует сам себя
      (планировщик держит `pipeline.lock`, а вложенный `full-sync` его «занимает»
      повторно и не отпускает раньше времени);
    * `reentrant=False` — честная взаимоисключаемость для Telegram-сессии.
    """

    def __init__(
        self,
        path: str | os.PathLike[str],
        *,
        reentrant: bool = True,
        timeout: float = 0.0,
    ) -> None:
        self.path = Path(path)
        self.reentrant = bool(reentrant)
        self.default_timeout = max(0.0, float(timeout or 0.0))
        self.acquired = False
        self._fd: int | None = None
        self._borrowed = False
        self._tid: int | None = None

    def _key(self) -> str:
        try:
            return str(self.path.resolve())
        except OSError:
            return os.path.abspath(str(self.path))

    @staticmethod
    def _try_lock(fd: int) -> bool:
        if fcntl is not None:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                return True
            except OSError:
                return False
        if msvcrt is not None:  # pragma: no cover — Windows
            try:
                os.lseek(fd, 0, os.SEEK_SET)
                msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
                return True
            except OSError:
                return False
        return True  # pragma: no cover — нет примитивов: best-effort

    @staticmethod
    def _unlock(fd: int) -> None:
        if fcntl is not None:
            try:
                fcntl.flock(fd, fcntl.LOCK_UN)
            except OSError:
                pass
        elif msvcrt is not None:  # pragma: no cover — Windows
            try:
                os.lseek(fd, 0, os.SEEK_SET)
                msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
            except OSError:
                pass

    def acquire(self, timeout: float | None = None) -> bool:
        """Захватывает lock; ждёт до `timeout` секунд. True — lock наш."""
        if self.acquired:
            return True
        key = self._key()
        tid = threading.get_ident()
        if self.reentrant:
            with _REGISTRY_LOCK:
                entry = _HELD.get((key, tid))
                if entry is not None:
                    owner, count = entry
                    _HELD[(key, tid)] = (owner, count + 1)
                    self._tid = tid
                    self.acquired = True
                    self._borrowed = True
                    return True
        limit = self.default_timeout if timeout is None else max(0.0, float(timeout))
        deadline = time.monotonic() + limit
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
        except OSError:
            pass
        while True:
            try:
                fd = os.open(str(self.path), os.O_RDWR | os.O_CREAT, 0o644)
            except OSError as exc:  # noqa: BLE001 — не роняем прогон из-за ФС
                print(
                    f"WARN: не удалось открыть lock {self.path}: {exc}",
                    file=sys.stderr,
                    flush=True,
                )
                return False
            if self._try_lock(fd):
                try:
                    os.ftruncate(fd, 0)
                    os.write(fd, f"{os.getpid()}\n".encode("ascii"))
                except OSError:
                    pass
                self._fd = fd
                self._tid = tid
                self.acquired = True
                self._borrowed = False
                if self.reentrant:
                    with _REGISTRY_LOCK:
                        _HELD[(key, tid)] = (self, 1)
                return True
            os.close(fd)
            if time.monotonic() >= deadline:
                return False
            time.sleep(0.2)

    def release(self) -> None:
        """Отпускает lock (для reentrant-«займа» уменьшает refcount)."""
        if not self.acquired:
            return
        key = self._key()
        tid = self._tid if self._tid is not None else threading.get_ident()
        if self._borrowed:
            if self.reentrant:
                with _REGISTRY_LOCK:
                    entry = _HELD.get((key, tid))
                    if entry is not None:
                        owner, count = entry
                        if count > 1:
                            _HELD[(key, tid)] = (owner, count - 1)
            self._borrowed = False
            self._tid = None
            self.acquired = False
            return
        if self.reentrant:
            with _REGISTRY_LOCK:
                entry = _HELD.get((key, tid))
                if entry is not None and entry[0] is self:
                    _HELD.pop((key, tid), None)
        fd = self._fd
        self._fd = None
        self._tid = None
        self.acquired = False
        if fd is not None:
            try:
                self._unlock(fd)
            finally:
                try:
                    os.close(fd)
                except OSError:
                    pass

    def __enter__(self) -> "FileLock":
        self.acquire()
        return self

    def __exit__(self, *_exc: object) -> bool:
        self.release()
        return False


def lock_path(path: str | os.PathLike[str] | None = None) -> Path:
    """Путь к lock-файлу (можно переопределить через SCRAPER_OVERNIGHT_LOCK)."""
    if path:
        return Path(path)
    return Path(os.getenv("SCRAPER_OVERNIGHT_LOCK") or DEFAULT_LOCK_PATH)


def read_lock_pid(path: str | os.PathLike[str] | None = None) -> int | None:
    """PID из lock-файла; None — файла нет или он битый."""
    try:
        raw = lock_path(path).read_text(encoding="utf-8").strip()
    except OSError:
        return None
    first = raw.split()[0] if raw else ""
    try:
        pid = int(first)
    except (TypeError, ValueError):
        return None
    return pid if pid > 0 else None


def process_alive(pid: int) -> bool:
    """Живой ли процесс (posix-сигнал 0 не убивает, только проверяет)."""
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        # Процесс есть, но чужой — для нас это «жив».
        return True
    except OSError:
        return False
    return True


def overnight_pid(path: str | os.PathLike[str] | None = None) -> int | None:
    """PID активного ночного прогона или None (файла нет / процесс умер)."""
    pid = read_lock_pid(path)
    if pid is None:
        return None
    return pid if process_alive(pid) else None


def acquire(path: str | os.PathLike[str] | None = None) -> bool:
    """Ставит блокировку текущим процессом атомарно (`O_CREAT | O_EXCL`)."""
    target = lock_path(path)
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
    except OSError:
        pass
    payload = f"{os.getpid()}\n".encode("utf-8")
    for _attempt in range(2):
        try:
            fd = os.open(str(target), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644)
        except FileExistsError:
            active = overnight_pid(target)
            if active is not None and active != os.getpid():
                return False
            if active == os.getpid():
                return True
            try:
                target.unlink()
            except OSError:
                return False
            continue
        except OSError as exc:  # noqa: BLE001 — блокировка не должна ронять прогон
            print(f"WARN: не удалось создать {target}: {exc}", file=sys.stderr, flush=True)
            return False
        try:
            os.write(fd, payload)
        finally:
            os.close(fd)
        return True
    return False


def release(path: str | os.PathLike[str] | None = None) -> None:
    """Снимает блокировку, только если она наша."""
    pid = read_lock_pid(path)
    if pid not in (None, os.getpid()):
        return
    try:
        lock_path(path).unlink()
    except OSError:
        pass


def pipeline_lock(
    path: str | os.PathLike[str] | None = None, *, timeout: float = 0.0
) -> FileLock:
    """Lock всего пайплайна scraper (full-sync, overnight, harvest, тик планировщика)."""
    return FileLock(path or default_pipeline_lock_path(), reentrant=True, timeout=timeout)


def telegram_lock(
    path: str | os.PathLike[str] | None = None, *, timeout: float = 0.0
) -> FileLock:
    """Lock Telethon-сессии: два процесса не должны трогать одну сессию одновременно."""
    return FileLock(path or default_telegram_lock_path(), reentrant=False, timeout=timeout)


def github_lock(
    path: str | os.PathLike[str] | None = None, *, timeout: float = 0.0
) -> FileLock:
    """Изолированный lock для цикла GitHub/GitLab + GitHub Discovery."""
    return FileLock(path or default_github_lock_path(), reentrant=True, timeout=timeout)


def web_lock(
    path: str | os.PathLike[str] | None = None, *, timeout: float = 0.0
) -> FileLock:
    """Изолированный lock для цикла сайтов МАИ, отзывов и Web Discovery."""
    return FileLock(path or default_web_lock_path(), reentrant=True, timeout=timeout)


def maintenance_lock(
    path: str | os.PathLike[str] | None = None, *, timeout: float = 0.0
) -> FileLock:
    """Изолированный lock для autoheal и ночного обслуживания."""
    return FileLock(path or default_maintenance_lock_path(), reentrant=True, timeout=timeout)


def lock_is_held(
    path: str | os.PathLike[str] | None = None,
    *,
    kind: str = "pipeline",
) -> bool:
    """Занят ли lock другим/текущим процессом (проба без ожидания)."""
    default_map = {
        "telegram": default_telegram_lock_path,
        "github": default_github_lock_path,
        "web": default_web_lock_path,
        "maintenance": default_maintenance_lock_path,
        "pipeline": default_pipeline_lock_path,
    }
    target = path or default_map.get(kind, default_pipeline_lock_path)()
    probe = FileLock(target, reentrant=False)
    if probe.acquire(timeout=0.0):
        probe.release()
        return False
    return True
