"""Обезличивание кода, TeX, Markdown/TXT и Jupyter Notebook (Фаза F.2)."""
from __future__ import annotations

import base64
import json
import re
from typing import Any

from mai_common.privacy_core import (
    residual_code_pii as _core_residual_code_pii,
    sanitize_code_text as _core_sanitize_code_text,
)

from .image_redactor import _sanitize_image_bytes
from .models import SanitizeResult, _CODE_EXTS, _clean_ext, _mime_for, build_sanitize_meta, pkg_attr
from .text_shield import (
    SanitizeContext,
    _LOCAL_PATH_RE,
    _detect_residual_pii,
    _mask_local_paths,
    _mask_secrets,
    _resolve_sanitize_context,
    _sanitize_text_strict,
)

_FENCED_CODE_RE = re.compile(r"(```[\s\S]*?```)")


def _sanitize_code_text(
    text: str,
    *,
    owner_login: str = "",
    repo_name: str = "",
    is_tex: bool = False,
) -> tuple[str, int]:
    code_fn = pkg_attr("_core_sanitize_code_text", _core_sanitize_code_text)
    cleaned = code_fn(
        text,
        owner_login=owner_login,
        repo_name=repo_name,
        strict=True,
        is_tex=is_tex,
    )
    return cleaned, (1 if cleaned != text else 0)


def _sanitize_ipynb_bytes(
    data: bytes,
    *,
    anonymous: bool,
    official_source: bool,
    owner_login: str = "",
    repo_name: str = "",
) -> SanitizeResult:
    try:
        nb = json.loads(data.decode("utf-8-sig"))
    except Exception:  # noqa: BLE001
        return SanitizeResult(
            ok=False, status="manual_review", clean_bytes=None, ext="ipynb",
            mime_type=_mime_for("ipynb"), note="invalid_ipynb",
            meta=build_sanitize_meta(mode="notebook"),
        )
    if not isinstance(nb, dict) or not isinstance(nb.get("cells"), list):
        return SanitizeResult(
            ok=False, status="manual_review", clean_bytes=None, ext="ipynb",
            mime_type=_mime_for("ipynb"), note="invalid_ipynb",
            meta=build_sanitize_meta(mode="notebook"),
        )

    code_fn = pkg_attr("_core_sanitize_code_text", _core_sanitize_code_text)
    residual_code_fn = pkg_attr("_core_residual_code_pii", _core_residual_code_pii)
    mask_paths_fn = pkg_attr("_mask_local_paths", _mask_local_paths)
    mask_secrets_fn = pkg_attr("_mask_secrets", _mask_secrets)
    img_bytes_fn = pkg_attr("_sanitize_image_bytes", _sanitize_image_bytes)

    redactions = 0
    meta = nb.get("metadata")
    if isinstance(meta, dict):
        for key in ("authors", "colab", "widgets"):
            if key in meta:
                del meta[key]
                redactions += 1
        ks = meta.get("kernelspec")
        if isinstance(ks, dict):
            for k, v in list(ks.items()):
                if isinstance(v, str):
                    nv = v
                    if _LOCAL_PATH_RE.search(nv):
                        nv = mask_paths_fn(nv)[0]
                    nv, s_cnt = mask_secrets_fn(nv)
                    if nv != v or s_cnt:
                        ks[k] = nv
                        redactions += 1

    md_check_parts: list[str] = []
    text_check_parts: list[str] = []
    for cell in nb["cells"]:
        if not isinstance(cell, dict):
            continue
        cell_type = str(cell.get("cell_type") or "")
        if cell_type == "code" and cell.get("execution_count") is not None:
            cell["execution_count"] = None
            redactions += 1
        src = cell.get("source")
        is_list = isinstance(src, list)
        src_text = "".join(str(x) for x in src) if is_list else str(src or "")
        if anonymous and not official_source:
            if cell_type == "markdown":
                cleaned_src, md_red = _sanitize_markdown_with_fences(
                    src_text, owner_login=owner_login, repo_name=repo_name
                )
                redactions += md_red
                md_check_parts.append(cleaned_src)
            else:
                cleaned_src, c_red = _sanitize_code_text(
                    src_text, owner_login=owner_login, repo_name=repo_name
                )
                redactions += c_red
                text_check_parts.append(cleaned_src)
            if cleaned_src != src_text:
                redactions += 1
                cell["source"] = cleaned_src.splitlines(keepends=True) if is_list else cleaned_src

        if cell_type == "code" and isinstance(cell.get("outputs"), list) and anonymous and not official_source:
            new_outputs: list[dict[str, Any]] = []
            for out in cell["outputs"]:
                if not isinstance(out, dict):
                    continue
                out_type = str(out.get("output_type") or "")
                if out_type == "error":
                    redactions += 1
                    continue
                if out_type == "stream":
                    raw_t = out.get("text")
                    txt = "".join(str(x) for x in raw_t) if isinstance(raw_t, list) else str(raw_t or "")
                    if residual_code_fn(txt, owner_login=owner_login, repo_name=repo_name, strict=True):
                        redactions += 1
                        continue
                    new_outputs.append(out)
                    text_check_parts.append(txt)
                    continue
                data_obj = out.get("data")
                if isinstance(data_obj, dict):
                    cleaned_data: dict[str, Any] = {}
                    drop_output = False
                    for mime_k, val in data_obj.items():
                        if mime_k in ("image/png", "image/jpeg"):
                            b64 = "".join(val) if isinstance(val, list) else str(val or "")
                            try:
                                img_raw = base64.b64decode(b64)
                            except Exception:  # noqa: BLE001
                                drop_output = True
                                break
                            img_ext = "png" if mime_k == "image/png" else "jpeg"
                            img_res = img_bytes_fn(
                                img_raw, img_ext, anonymous=True, official_source=False,
                                owner_login=owner_login, repo_name=repo_name,
                            )
                            if not img_res.ok or img_res.clean_bytes is None:
                                drop_output = True
                                redactions += 1
                                break
                            cleaned_data[mime_k] = base64.b64encode(img_res.clean_bytes).decode("ascii")
                            redactions += img_res.redactions_count
                        elif mime_k.startswith("text/"):
                            txt = "".join(str(x) for x in val) if isinstance(val, list) else str(val or "")
                            if residual_code_fn(txt, owner_login=owner_login, repo_name=repo_name, strict=True):
                                c_txt = code_fn(
                                    txt, owner_login=owner_login, repo_name=repo_name, strict=True
                                )
                                cleaned_data[mime_k] = c_txt.splitlines(keepends=True) if isinstance(val, list) else c_txt
                                redactions += 1
                                text_check_parts.append(c_txt)
                            else:
                                cleaned_data[mime_k] = val
                                text_check_parts.append(txt)
                    if not drop_output and cleaned_data:
                        new_out = dict(out)
                        new_out["data"] = cleaned_data
                        new_outputs.append(new_out)
            cell["outputs"] = new_outputs

    out_bytes = json.dumps(nb, ensure_ascii=False, indent=1).encode("utf-8")
    json.loads(out_bytes.decode("utf-8"))

    if official_source and not anonymous:
        return SanitizeResult(
            ok=True, status="skipped_official", clean_bytes=out_bytes, ext="ipynb",
            mime_type=_mime_for("ipynb"), redactions_count=redactions,
            meta=build_sanitize_meta(mode="skipped_official", redactions_count=redactions),
        )

    residual = residual_code_fn(
        "\n".join(text_check_parts), owner_login=owner_login, repo_name=repo_name, strict=True
    )
    for md_part in md_check_parts:
        for item in _detect_markdown_residual_pii(md_part, owner_login=owner_login, repo_name=repo_name):
            if item not in residual:
                residual.append(item)
    if residual:
        return SanitizeResult(
            ok=False, status="failed", clean_bytes=None, ext="ipynb",
            mime_type=_mime_for("ipynb"), note="residual_pii",
            residual_pii=residual, redactions_count=redactions,
            meta=build_sanitize_meta(
                mode="notebook", redactions_count=redactions, categories=residual, residual_pii=residual,
            ),
        )
    return SanitizeResult(
        ok=True, status="clean", clean_bytes=out_bytes, ext="ipynb",
        mime_type=_mime_for("ipynb"), redactions_count=redactions,
        meta=build_sanitize_meta(
            mode="notebook", redactions_count=redactions,
            categories=(["notebook_redact"] if redactions > 0 else []),
        ),
    )


def _decode_text(data: bytes) -> str:
    for enc in ("utf-8-sig", "cp1251"):
        try:
            return data.decode(enc)
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", errors="replace")


def _sanitize_markdown_with_fences(
    text: str, *, owner_login: str = "", repo_name: str = ""
) -> tuple[str, int]:
    """Санитизирует Markdown/TXT, сохраняя fenced code-блоки (и `@param` в коде)."""
    sanitize_fn = pkg_attr("_sanitize_text_strict", _sanitize_text_strict)
    redactions = 0
    parts = _FENCED_CODE_RE.split(text)
    out: list[str] = []
    ctx, _teachers = _resolve_sanitize_context(body_mode=True)
    for idx, part in enumerate(parts):
        if idx % 2 == 1:
            cleaned, c_red = _sanitize_code_text(part, owner_login=owner_login, repo_name=repo_name)
            redactions += c_red
            out.append(cleaned)
        else:
            cleaned = sanitize_fn(
                part,
                owner_login=owner_login,
                repo_name=repo_name,
                preserve_code_at=True,
                body_mode=True,
                context=ctx,
            )
            if cleaned != part:
                redactions += 1
            out.append(cleaned)
    return "".join(out), redactions


def _detect_markdown_residual_pii(
    text: str, *, owner_login: str = "", repo_name: str = ""
) -> list[str]:
    """Проверяет остаточные ПДн в Markdown: прозу текстовым детектором, code-fences — кодовым."""
    residual_fn = pkg_attr("_detect_residual_pii", _detect_residual_pii)
    residual_code_fn = pkg_attr("_core_residual_code_pii", _core_residual_code_pii)
    issues: list[str] = []
    ctx, _teachers = _resolve_sanitize_context(body_mode=True)
    for idx, part in enumerate(_FENCED_CODE_RE.split(text)):
        if idx % 2 == 1:
            part_issues = residual_code_fn(
                part, owner_login=owner_login, repo_name=repo_name, strict=True
            )
        else:
            part_issues = residual_fn(
                part,
                owner_login=owner_login,
                repo_name=repo_name,
                preserve_code_at=True,
                body_mode=True,
                context=ctx,
            )
        for item in part_issues:
            if item not in issues:
                issues.append(item)
    return issues


def _sanitize_plain_or_code(
    data: bytes,
    ext: str,
    *,
    anonymous: bool,
    official_source: bool,
    owner_login: str = "",
    repo_name: str = "",
) -> SanitizeResult:
    residual_code_fn = pkg_attr("_core_residual_code_pii", _core_residual_code_pii)
    clean_ext = _clean_ext(ext)
    raw_text = _decode_text(data)
    if official_source and not anonymous:
        return SanitizeResult(
            ok=True, status="skipped_official", clean_bytes=raw_text.encode("utf-8"),
            ext=clean_ext, mime_type=_mime_for(clean_ext),
            meta=build_sanitize_meta(mode="skipped_official"),
        )

    is_code = f".{clean_ext}" in _CODE_EXTS
    is_tex = clean_ext == "tex"
    if is_code or is_tex:
        cleaned, redactions = _sanitize_code_text(
            raw_text, owner_login=owner_login, repo_name=repo_name, is_tex=is_tex
        )
        residual = residual_code_fn(
            cleaned, owner_login=owner_login, repo_name=repo_name, strict=True
        )
    else:
        cleaned, redactions = _sanitize_markdown_with_fences(
            raw_text, owner_login=owner_login, repo_name=repo_name
        )
        residual = _detect_markdown_residual_pii(
            cleaned, owner_login=owner_login, repo_name=repo_name
        )
    if residual:
        return SanitizeResult(
            ok=False, status="failed", clean_bytes=None, ext=clean_ext,
            mime_type=_mime_for(clean_ext), note="residual_pii",
            residual_pii=residual, redactions_count=redactions,
            meta=build_sanitize_meta(
                mode="code", redactions_count=redactions, categories=residual, residual_pii=residual,
            ),
        )
    return SanitizeResult(
        ok=True, status="clean", clean_bytes=cleaned.encode("utf-8"),
        ext=clean_ext, mime_type=_mime_for(clean_ext), redactions_count=redactions,
        meta=build_sanitize_meta(
            mode="code", redactions_count=redactions,
            categories=(["code_redact"] if redactions > 0 else []),
        ),
    )
