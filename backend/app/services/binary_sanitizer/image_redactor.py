"""Обезличивание изображений и построчная OCR-редакция `BinarySanitizer` (Фаза F.2)."""
from __future__ import annotations

import io
import re
from typing import Any

from PIL import Image, ImageDraw, ImageOps

from .drawing_stamp import (
    DrawingClassification,
    _words_from_ocr_data,
    classify_raster_drawing_page,
    plan_drawing_redactions,
    verify_drawing_words,
)
from .models import (
    OCR_MAX_SIDE,
    OCR_REDACT_PADDING_PX,
    SUBPROCESS_TIMEOUT,
    SanitizeResult,
    _clean_ext,
    _import_pytesseract,
    _mime_for,
    build_sanitize_meta,
    pkg_attr,
)
from .text_shield import (
    SanitizeContext,
    _detect_residual_pii,
    _find_changed_token_indices,
    _resolve_sanitize_context,
    _sanitize_text_strict,
)


def _clean_image_pixels(image: Image.Image) -> Image.Image:
    """Копирует пиксели в чистый RGB-холст без EXIF/IPTC/XMP/ICC/thumbnails."""
    try:
        transposed = ImageOps.exif_transpose(image)
    except Exception:  # noqa: BLE001
        transposed = image
    if transposed.mode != "RGB":
        transposed = transposed.convert("RGB")
    clean = Image.new("RGB", transposed.size)
    clean.paste(transposed)
    return clean


def _save_clean_image(image: Image.Image, ext: str) -> tuple[bytes, str, str]:
    clean_ext = _clean_ext(ext)
    buf = io.BytesIO()
    if clean_ext in ("jpg", "jpeg"):
        image.save(buf, format="JPEG", quality=88, optimize=True)
        return buf.getvalue(), "jpeg", "image/jpeg"
    if clean_ext == "webp":
        image.save(buf, format="WEBP", quality=88, method=4)
        return buf.getvalue(), "webp", "image/webp"
    image.save(buf, format="PNG", optimize=True)
    return buf.getvalue(), "png", "image/png"


def _ocr_group_lines(ocr_data: dict[str, list[Any]]) -> list[list[dict[str, Any]]]:
    n = len(ocr_data.get("text") or [])
    grouped: dict[tuple[int, int, int], list[dict[str, Any]]] = {}
    for i in range(n):
        word = str(ocr_data["text"][i] or "").strip()
        if not word:
            continue
        try:
            conf = float(ocr_data["conf"][i])
        except (TypeError, ValueError):
            conf = -1.0
        if conf < 0:
            continue
        key = (
            int(ocr_data["block_num"][i]),
            int(ocr_data["par_num"][i]),
            int(ocr_data["line_num"][i]),
        )
        grouped.setdefault(key, []).append(
            {
                "text": word,
                "left": int(ocr_data["left"][i]),
                "top": int(ocr_data["top"][i]),
                "width": int(ocr_data["width"][i]),
                "height": int(ocr_data["height"][i]),
            }
        )
    lines = list(grouped.values())
    for words in lines:
        words.sort(key=lambda item: (item["left"], item["top"]))
    lines.sort(key=lambda words: (min(w["top"] for w in words), min(w["left"] for w in words)))
    return lines


def _prepare_ocr_gray(clean: Image.Image) -> tuple[Image.Image, float]:
    w, h = clean.size
    longest = max(w, h)
    scale = 1.0
    ocr_img = clean.convert("L")
    if longest > OCR_MAX_SIDE:
        scale = OCR_MAX_SIDE / float(longest)
        ocr_img = ocr_img.resize(
            (max(1, int(w * scale)), max(1, int(h * scale))),
            Image.LANCZOS,
        )
    return ocr_img, scale


def _maybe_autorotate_drawing(
    clean: Image.Image,
    ocr_img: Image.Image,
    pytesseract: Any,
    classification: DrawingClassification,
    ocr_words_count: int,
) -> tuple[Image.Image, bool]:
    """При высокой плотности линий и пустом OCR 0° пробует OSD-поворот 90/180/270."""
    if classification.is_drawing or classification.edge_density < 0.005 or ocr_words_count >= 6:
        return clean, False
    osd_fn = getattr(pytesseract, "image_to_osd", None)
    if not callable(osd_fn):
        return clean, False
    try:
        osd_text = str(osd_fn(ocr_img, timeout=SUBPROCESS_TIMEOUT) or "")
    except Exception:  # noqa: BLE001
        return clean, False
    m = re.search(r"Rotate:\s*(90|180|270)\b", osd_text)
    if not m:
        return clean, False
    deg = int(m.group(1))
    rot_map = {90: Image.ROTATE_270, 180: Image.ROTATE_180, 270: Image.ROTATE_90}
    return clean.transpose(rot_map[deg]), True


def _redact_pil_image(
    image: Image.Image,
    *,
    anonymous: bool,
    owner_login: str = "",
    repo_name: str = "",
    context: SanitizeContext | None = None,
    telemetry: dict[str, Any] | None = None,
) -> tuple[Image.Image, int, list[str]]:
    """Чистит метаданные и (для `anonymous=True`) физически закрашивает ПДн по OCR."""
    clean = _clean_image_pixels(image)
    if not anonymous:
        return clean, 0, []

    pytesseract = pkg_attr("_import_pytesseract", _import_pytesseract)()
    ocr_group_fn = pkg_attr("_ocr_group_lines", _ocr_group_lines)
    sanitize_fn = pkg_attr("_sanitize_text_strict", _sanitize_text_strict)
    changed_fn = pkg_attr("_find_changed_token_indices", _find_changed_token_indices)
    residual_fn = pkg_attr("_detect_residual_pii", _detect_residual_pii)

    base_ctx, teachers = _resolve_sanitize_context(
        body_mode=True,
        page_index=(context.page_index if context is not None else 0),
        context=context,
    )
    redactions = 0
    residual: list[str] = []
    draw = ImageDraw.Draw(clean)
    drawing_cls: DrawingClassification | None = None

    for attempt in range(2):
        w, h = clean.size
        ocr_img, scale = _prepare_ocr_gray(clean)
        ocr_data = pytesseract.image_to_data(
            ocr_img,
            lang="rus+eng",
            output_type=pytesseract.Output.DICT,
            timeout=SUBPROCESS_TIMEOUT,
        )
        ocr_words = _words_from_ocr_data(ocr_data)
        if attempt == 0:
            drawing_cls = classify_raster_drawing_page(
                clean, ocr_words=ocr_words, ocr_size=ocr_img.size
            )
            rotated_img, did_rotate = _maybe_autorotate_drawing(
                clean, ocr_img, pytesseract, drawing_cls, len(ocr_words)
            )
            if did_rotate:
                clean = rotated_img
                draw = ImageDraw.Draw(clean)
                w, h = clean.size
                ocr_img, scale = _prepare_ocr_gray(clean)
                ocr_data = pytesseract.image_to_data(
                    ocr_img,
                    lang="rus+eng",
                    output_type=pytesseract.Output.DICT,
                    timeout=SUBPROCESS_TIMEOUT,
                )
                ocr_words = _words_from_ocr_data(ocr_data)
                drawing_cls = classify_raster_drawing_page(
                    clean, ocr_words=ocr_words, ocr_size=ocr_img.size
                )

        attempt_ctx = SanitizeContext(
            body_mode=True,
            page_index=base_ctx.page_index,
            in_bibliography=base_ctx.in_bibliography,
            protected_teachers=teachers,
        )
        rects_to_draw: list[tuple[int, int, int, int]] = []
        inv = 1.0 / scale

        if drawing_cls is not None and drawing_cls.is_drawing:
            draw_cats: list[str] = []
            raw_boxes = plan_drawing_redactions(
                ocr_words,
                drawing_cls,
                page_size=ocr_img.size,
                owner_login=owner_login,
                repo_name=repo_name,
                context=attempt_ctx,
                categories_out=draw_cats,
            )
            if telemetry is not None:
                telemetry["mode"] = "drawing_gost_stamp"
                telemetry["drawing_rotation"] = drawing_cls.rotation
                cats = telemetry.setdefault("categories", [])
                for c in draw_cats:
                    if c not in cats:
                        cats.append(c)
            for bx0, by0, bx1, by1 in raw_boxes:
                bh = max(4.0, (by1 - by0) * inv)
                pad_x = min(OCR_REDACT_PADDING_PX, max(2, int(0.15 * bh)))
                pad_y = min(3, max(1, int(0.12 * bh)))
                rects_to_draw.append(
                    (
                        max(0, int(bx0 * inv - pad_x)),
                        max(0, int(by0 * inv - pad_y)),
                        min(w, int(bx1 * inv + pad_x)),
                        min(h, int(by1 * inv + pad_y)),
                    )
                )
            if not rects_to_draw:
                residual = verify_drawing_words(
                    ocr_words,
                    drawing_cls,
                    page_size=ocr_img.size,
                    owner_login=owner_login,
                    repo_name=repo_name,
                    context=attempt_ctx,
                )
                break
        else:
            lines = ocr_group_fn(ocr_data)
            lines.sort(key=lambda words: (min(w_i["top"] for w_i in words), min(w_i["left"] for w_i in words)))
            full_lines: list[str] = []
            for words in lines:
                orig_tokens = [item["text"] for item in words]
                line_text = " ".join(orig_tokens)
                full_lines.append(line_text)
                sanitized = sanitize_fn(
                    line_text,
                    owner_login=owner_login,
                    repo_name=repo_name,
                    body_mode=True,
                    context=attempt_ctx,
                    protected_teachers=teachers,
                )
                bad = changed_fn(orig_tokens, sanitized, ocr_fuzzy=True)
                if not bad:
                    continue
                if telemetry is not None:
                    cats = telemetry.setdefault("categories", [])
                    for c in (
                        residual_fn(
                            line_text,
                            owner_login=owner_login,
                            repo_name=repo_name,
                            check_ocr_fuzzy=True,
                            body_mode=True,
                            protected_teachers=teachers,
                        )
                        or ["person"]
                    ):
                        if c not in cats:
                            cats.append(c)
                runs: list[list[int]] = []
                for idx in bad:
                    if runs and idx == runs[-1][-1] + 1:
                        runs[-1].append(idx)
                    else:
                        runs.append([idx])
                for run in runs:
                    x0 = min(words[i]["left"] for i in run) * inv - OCR_REDACT_PADDING_PX
                    y0 = min(words[i]["top"] for i in run) * inv - OCR_REDACT_PADDING_PX
                    x1 = max(words[i]["left"] + words[i]["width"] for i in run) * inv + OCR_REDACT_PADDING_PX
                    y1 = max(words[i]["top"] + words[i]["height"] for i in run) * inv + OCR_REDACT_PADDING_PX
                    rects_to_draw.append(
                        (max(0, int(x0)), max(0, int(y0)), min(w, int(x1)), min(h, int(y1)))
                    )

            if not rects_to_draw:
                residual = residual_fn(
                    "\n".join(full_lines),
                    owner_login=owner_login,
                    repo_name=repo_name,
                    check_ocr_fuzzy=True,
                    body_mode=True,
                    protected_teachers=teachers,
                )
                break

        for rect in rects_to_draw:
            draw.rectangle(rect, fill=(20, 20, 20))
            redactions += 1

        if attempt == 1:
            check_img, check_scale = _prepare_ocr_gray(clean)
            if drawing_cls is not None and drawing_cls.is_drawing:
                check_data = pytesseract.image_to_data(
                    check_img,
                    lang="rus+eng",
                    output_type=pytesseract.Output.DICT,
                    timeout=SUBPROCESS_TIMEOUT,
                )
                check_words = _words_from_ocr_data(check_data)
                check_cls = classify_raster_drawing_page(
                    clean, ocr_words=check_words, ocr_size=check_img.size
                )
                eff_cls = check_cls if check_cls.is_drawing else drawing_cls
                # Если OCR в масштабе `check_scale` совпадает с `scale`, используем `eff_cls` с актуальным `ocr_size`
                if eff_cls.stamp_bbox is not None and drawing_cls.stamp_bbox is not None and not check_cls.is_drawing:
                    ratio = check_scale / scale if scale else 1.0
                    sb = drawing_cls.stamp_bbox
                    ub = drawing_cls.upright_stamp_bbox or sb
                    eff_cls = DrawingClassification(
                        is_drawing=True,
                        rotation=drawing_cls.rotation,
                        stamp_bbox=(sb[0] * ratio, sb[1] * ratio, sb[2] * ratio, sb[3] * ratio),
                        upright_stamp_bbox=(ub[0] * ratio, ub[1] * ratio, ub[2] * ratio, ub[3] * ratio),
                        upright_size=(drawing_cls.upright_size[0] * ratio, drawing_cls.upright_size[1] * ratio),
                        edge_density=drawing_cls.edge_density,
                        stamp_anchors=drawing_cls.stamp_anchors,
                    )
                residual = verify_drawing_words(
                    check_words,
                    eff_cls,
                    page_size=check_img.size,
                    owner_login=owner_login,
                    repo_name=repo_name,
                    context=attempt_ctx,
                )
            else:
                check_text = pytesseract.image_to_string(
                    check_img, lang="rus+eng", timeout=SUBPROCESS_TIMEOUT
                )
                residual = residual_fn(
                    check_text,
                    owner_login=owner_login,
                    repo_name=repo_name,
                    check_ocr_fuzzy=True,
                    body_mode=True,
                    protected_teachers=teachers,
                )

    return clean, redactions, residual


def _sanitize_image_bytes(
    data: bytes,
    ext: str,
    *,
    anonymous: bool,
    official_source: bool,
    owner_login: str = "",
    repo_name: str = "",
) -> SanitizeResult:
    redact_fn = pkg_attr("_redact_pil_image", _redact_pil_image)
    tel: dict[str, Any] = {"mode": "image", "categories": [], "drawing_rotation": None}
    kw: dict[str, Any] = {"telemetry": tel} if redact_fn is _redact_pil_image else {}
    try:
        with Image.open(io.BytesIO(data)) as raw_img:
            raw_img.load()
            clean_img, redactions, residual = redact_fn(
                raw_img,
                anonymous=anonymous and not official_source,
                owner_login=owner_login,
                repo_name=repo_name,
                **kw,
            )
    except Exception as exc:  # noqa: BLE001
        return SanitizeResult(
            ok=False,
            status="failed",
            clean_bytes=None,
            ext=_clean_ext(ext),
            mime_type=_mime_for(ext),
            note=f"image_error:{type(exc).__name__}",
            meta=build_sanitize_meta(mode="image"),
        )

    eff_mode = "skipped_official" if (official_source and not anonymous) else str(tel.get("mode") or "image")
    if residual:
        return SanitizeResult(
            ok=False,
            status="failed",
            clean_bytes=None,
            ext=_clean_ext(ext),
            mime_type=_mime_for(ext),
            note="residual_pii",
            residual_pii=residual,
            redactions_count=redactions,
            pages_count=1,
            meta=build_sanitize_meta(
                mode=eff_mode,
                redactions_count=redactions,
                categories=(tel.get("categories") or residual),
                residual_pii=residual,
                drawing_rotation=tel.get("drawing_rotation"),
            ),
        )

    out_bytes, out_ext, out_mime = _save_clean_image(clean_img, ext)
    status = "skipped_official" if official_source and not anonymous else "clean"
    return SanitizeResult(
        ok=True,
        status=status,
        clean_bytes=out_bytes,
        ext=out_ext,
        mime_type=out_mime,
        note="",
        residual_pii=[],
        redactions_count=redactions,
        pages_count=1,
        meta=build_sanitize_meta(
            mode=eff_mode,
            redactions_count=redactions,
            categories=tel.get("categories") or [],
            drawing_rotation=tel.get("drawing_rotation"),
        ),
    )
