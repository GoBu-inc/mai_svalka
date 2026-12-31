"""Геометрия углового штампа ГОСТ 2.104 (ЕСКД) и классификация векторных/растровых листов."""
from __future__ import annotations

import re
import statistics
from dataclasses import dataclass
from typing import Any, Sequence

from PIL import Image, ImageFilter

_DRAWING_MIN_PATHS = 40
_DRAWING_MAX_TEXT_RATIO = 0.28
_DRAWING_MAX_WORDS = 260
_RASTER_MIN_EDGE_DENSITY = 0.005
_RASTER_EDGE_THRESHOLD = 28

_ESKD_CORE_ANCHORS = (
    ("разраб", re.compile(r"^разраб\.?$|^разработал[аи]?$", re.IGNORECASE)),
    ("пров", re.compile(r"^пров\.?$|^проверил[аи]?$", re.IGNORECASE)),
    ("т.контр", re.compile(r"^т\.?\s*контр\.?$", re.IGNORECASE)),
    ("н.контр", re.compile(r"^н\.?\s*контр\.?$|^нормоконтр\w*$", re.IGNORECASE)),
    ("утв", re.compile(r"^утв\.?$|^утвердил[аи]?$", re.IGNORECASE)),
    ("лит", re.compile(r"^лит\.?$", re.IGNORECASE)),
    ("масштаб", re.compile(r"^масштаб$", re.IGNORECASE)),
    ("лист", re.compile(r"^лист$", re.IGNORECASE)),
    ("листов", re.compile(r"^листов$", re.IGNORECASE)),
    ("изм", re.compile(r"^изм\.?$", re.IGNORECASE)),
    ("докум", re.compile(r"^№?\s*докум\.?$", re.IGNORECASE)),
)
_ESKD_EXTRA_ANCHORS = (
    ("чертил", re.compile(r"^чертил[аи]?$", re.IGNORECASE)),
    ("выполнил", re.compile(r"^выполнил[аи]?$", re.IGNORECASE)),
    ("подп", re.compile(r"^подп\.?$", re.IGNORECASE)),
    ("дата", re.compile(r"^дата$", re.IGNORECASE)),
)


@dataclass(frozen=True)
class WordBox:
    """Координаты слова (векторный PDF или OCR) с текстом."""

    x0: float
    y0: float
    x1: float
    y1: float
    text: str

    @property
    def yc(self) -> float:
        return 0.5 * (self.y0 + self.y1)

    @property
    def h(self) -> float:
        return max(1.0, self.y1 - self.y0)


@dataclass(frozen=True)
class DrawingClassification:
    """Результат классификации страницы/изображения как чертежа ГОСТ 2.104."""

    is_drawing: bool
    rotation: int = 0
    stamp_bbox: tuple[float, float, float, float] | None = None
    upright_stamp_bbox: tuple[float, float, float, float] | None = None
    upright_size: tuple[float, float] = (0.0, 0.0)
    drawings_count: int = 0
    text_area_ratio: float = 0.0
    edge_density: float = 0.0
    stamp_anchors: tuple[str, ...] = ()
    stamp_v_lines: tuple[float, ...] = ()


def _tok_norm(text: str) -> str:
    return str(text or "").strip().lower().replace("ё", "е")


def _to_upright(box: tuple[float, float, float, float], w: float, h: float, rot: int) -> tuple[float, float, float, float]:
    x0, y0, x1, y1 = box
    if rot == 180:
        return (w - x1, h - y1, w - x0, h - y0)
    if rot == 90:
        return (y0, w - x1, y1, w - x0)
    if rot == 270:
        return (h - y1, x0, h - y0, x1)
    return (x0, y0, x1, y1)


def _from_upright(box: tuple[float, float, float, float], w: float, h: float, rot: int) -> tuple[float, float, float, float]:
    ux0, uy0, ux1, uy1 = box
    if rot == 180:
        return (w - ux1, h - uy1, w - ux0, h - uy0)
    if rot == 90:
        return (w - uy1, ux0, w - uy0, ux1)
    if rot == 270:
        return (uy0, h - ux1, uy1, h - ux0)
    return (ux0, uy0, ux1, uy1)


def _upright_dims(w: float, h: float, rot: int) -> tuple[float, float]:
    return (h, w) if rot in (90, 270) else (w, h)


def _match_anchor_names(words: Sequence[WordBox]) -> list[tuple[str, WordBox, bool]]:
    """Ищет якоря штампа ГОСТ 2.104 (вкл. биграммы `Н. контр.`, `Т. контр.`, `№ докум.`)."""
    hits: list[tuple[str, WordBox, bool]] = []
    skip_idx: set[int] = set()
    n = len(words)
    for i, wb in enumerate(words):
        if i in skip_idx:
            continue
        low = _tok_norm(wb.text)
        if i + 1 < n:
            nxt = words[i + 1]
            if abs(wb.yc - nxt.yc) <= 0.7 * max(wb.h, nxt.h):
                pair = (low, _tok_norm(nxt.text))
                if pair in {("н.", "контр."), ("н.", "контр"), ("н", "контр."), ("н", "контр")}:
                    merged = WordBox(min(wb.x0, nxt.x0), min(wb.y0, nxt.y0), max(wb.x1, nxt.x1), max(wb.y1, nxt.y1), f"{wb.text} {nxt.text}")
                    hits.append(("н.контр", merged, True))
                    skip_idx.add(i + 1)
                    continue
                if pair in {("т.", "контр."), ("т.", "контр"), ("т", "контр."), ("т", "контр")}:
                    merged = WordBox(min(wb.x0, nxt.x0), min(wb.y0, nxt.y0), max(wb.x1, nxt.x1), max(wb.y1, nxt.y1), f"{wb.text} {nxt.text}")
                    hits.append(("т.контр", merged, True))
                    skip_idx.add(i + 1)
                    continue
                if pair in {("№", "докум."), ("№", "докум")}:
                    merged = WordBox(min(wb.x0, nxt.x0), min(wb.y0, nxt.y0), max(wb.x1, nxt.x1), max(wb.y1, nxt.y1), f"{wb.text} {nxt.text}")
                    hits.append(("докум", merged, False))
                    skip_idx.add(i + 1)
                    continue
        for name, pat in _ESKD_CORE_ANCHORS:
            if pat.match(low):
                hits.append((name, wb, name in ("разраб", "пров", "т.контр", "н.контр", "утв")))
                break
        else:
            for name, pat in _ESKD_EXTRA_ANCHORS:
                if pat.match(low):
                    hits.append((name, wb, name in ("чертил", "выполнил")))
                    break
    return hits


def _cluster_coords(coords: list[float], tol: float) -> list[float]:
    if not coords:
        return []
    ordered = sorted(coords)
    clusters: list[list[float]] = [[ordered[0]]]
    for val in ordered[1:]:
        if val - clusters[-1][-1] <= tol:
            clusters[-1].append(val)
        else:
            clusters.append([val])
    return [sum(c) / len(c) for c in clusters]


def _detect_vector_corner_grid(
    drawings: Sequence[dict[str, Any]], w: float, h: float, rot: int,
) -> tuple[tuple[float, float, float, float] | None, tuple[float, ...]]:
    """Ищет прямоугольную сетку штампа (~185x55 мм) в правом нижнем углу для поворота `rot`."""
    uw, uh = _upright_dims(w, h, rot)
    h_ys: list[float] = []
    h_xs: list[tuple[float, float]] = []
    v_xs: list[float] = []
    v_ys: list[tuple[float, float]] = []
    rect_boxes: list[tuple[float, float, float, float]] = []
    all_v_xs: list[float] = []

    def _add_seg(x0: float, y0: float, x1: float, y1: float) -> None:
        ux0, uy0, ux1, uy1 = _to_upright((min(x0, x1), min(y0, y1), max(x0, x1), max(y0, y1)), w, h, rot)
        if ux0 <= 0.03 * uw and ux1 >= 0.97 * uw and uy0 <= 0.05 * uh:
            return
        if uy0 <= 0.03 * uh and uy1 >= 0.97 * uh:
            return
        dx, dy = ux1 - ux0, uy1 - uy0
        if dy <= 3.0 and dx >= 0.04 * uw and ux1 >= 0.45 * uw and uy0 >= 0.65 * uh:
            h_ys.append(0.5 * (uy0 + uy1))
            h_xs.append((ux0, ux1))
        elif dx <= 3.0 and dy >= 0.02 * uh and uy1 >= 0.72 * uh:
            vx = 0.5 * (ux0 + ux1)
            if ux1 >= 0.05 * uw and uy0 >= 0.62 * uh:
                all_v_xs.append(vx)
            if ux1 >= 0.45 * uw and uy0 >= 0.62 * uh:
                v_xs.append(vx)
                v_ys.append((uy0, uy1))

    for d in drawings:
        for item in d.get("items") or ():
            kind = item[0]
            if kind == "l":
                p1, p2 = item[1], item[2]
                _add_seg(float(p1.x), float(p1.y), float(p2.x), float(p2.y))
            elif kind == "re":
                r = item[1]
                rx0, ry0, rx1, ry1 = _to_upright((float(r.x0), float(r.y0), float(r.x1), float(r.y1)), w, h, rot)
                rw, rh = rx1 - rx0, ry1 - ry0
                if rw < 0.04 * uw or rh < 0.02 * uh:
                    continue
                if rx0 <= 0.03 * uw and rx1 >= 0.97 * uw and ry0 <= 0.05 * uh and ry1 >= 0.95 * uh:
                    continue
                if rx1 >= 0.45 * uw and ry0 >= 0.65 * uh:
                    h_ys.extend((ry0, ry1))
                    h_xs.extend(((rx0, rx1), (rx0, rx1)))
                    all_v_xs.extend((rx0, rx1))
                    if rx0 >= 0.45 * uw:
                        v_xs.append(rx0)
                        v_ys.append((ry0, ry1))
                    v_xs.append(rx1)
                    v_ys.append((ry0, ry1))
                    if (
                        rx0 >= 0.05 * uw and rx1 >= 0.68 * uw and ry0 >= 0.65 * uh and ry1 >= 0.75 * uh
                        and 0.18 * uw <= rw <= 0.95 * uw and 0.05 * uh <= rh <= 0.40 * uh
                        and 1.3 <= (rw / max(1.0, rh)) <= 8.0
                    ):
                        rect_boxes.append((rx0, ry0, rx1, ry1))

    if rect_boxes:
        best_r = max(rect_boxes, key=lambda b: (b[2] - b[0]) * (b[3] - b[1]))
        v_cluster = tuple(_cluster_coords([vx for vx in all_v_xs if best_r[0] - 2 <= vx <= best_r[2] + 2], 4.0))
        return best_r, v_cluster

    dh = _cluster_coords(h_ys, 4.0)
    dv = _cluster_coords(v_xs, 4.0)
    if len(dh) >= 2 and len(dv) >= 2:
        gx0 = min(x0 for x0, _ in h_xs)
        gx1 = max(x1 for _, x1 in h_xs)
        gy0 = min(dh)
        gy1 = max(dh)
        gw, gh = gx1 - gx0, gy1 - gy0
        if (
            gx1 >= 0.68 * uw and gy1 >= 0.75 * uh
            and 0.18 * uw <= gw <= 0.95 * uw and 0.05 * uh <= gh <= 0.40 * uh
            and 1.3 <= (gw / max(1.0, gh)) <= 8.0
        ):
            v_cluster = tuple(_cluster_coords([vx for vx in all_v_xs if gx0 - 2 <= vx <= gx1 + 2], 4.0))
            return (gx0, gy0, gx1, gy1), v_cluster
    return None, ()


def _detect_raster_corner_grid(
    image: Image.Image, rot: int, orig_w: float, orig_h: float,
) -> tuple[tuple[float, float, float, float] | None, tuple[float, ...]]:
    """Морфологический поиск прямоугольной сетки штампа (H/V линии) на растре."""
    gray = image.convert("L")
    longest = max(gray.size)
    if longest > 800:
        s = 800.0 / float(longest)
        gray = gray.resize((max(1, int(gray.width * s)), max(1, int(gray.height * s))), Image.BILINEAR)
    if rot == 180:
        gray = gray.transpose(Image.ROTATE_180)
    elif rot == 90:
        gray = gray.transpose(Image.ROTATE_90)
    elif rot == 270:
        gray = gray.transpose(Image.ROTATE_270)

    sw, sh = gray.size
    cx0, cy0 = int(0.35 * sw), int(0.65 * sh)
    cw, ch = sw - cx0, sh - cy0
    if cw < 40 or ch < 25:
        return None, ()
    crop = gray.crop((cx0, cy0, sw, sh)).filter(ImageFilter.MinFilter(3))
    bin_crop = crop.point(lambda p: 1 if p < 200 else 0, mode="L")
    min_h = max(20, int(0.25 * cw))
    min_v = max(12, int(0.15 * ch))
    h_pat = re.compile(rb"\x01{" + str(min_h).encode("ascii") + rb",}")
    v_pat = re.compile(rb"\x01{" + str(min_v).encode("ascii") + rb",}")

    raw_h = bin_crop.tobytes()
    h_rows: list[int] = []
    h_spans: list[tuple[int, int]] = []
    for y in range(ch):
        row_b = raw_h[y * cw : (y + 1) * cw]
        ms = list(h_pat.finditer(row_b))
        if ms:
            h_rows.append(y)
            h_spans.append((min(m.start() for m in ms), max(m.end() for m in ms)))

    raw_v = bin_crop.transpose(Image.TRANSPOSE).tobytes()
    v_cols: list[int] = []
    v_spans: list[tuple[int, int]] = []
    for x in range(cw):
        col_b = raw_v[x * ch : (x + 1) * ch]
        ms = list(v_pat.finditer(col_b))
        if ms:
            v_cols.append(x)
            v_spans.append((min(m.start() for m in ms), max(m.end() for m in ms)))

    dh = _cluster_coords([float(r) for r in h_rows], 3.5)
    dv = _cluster_coords([float(c) for c in v_cols], 3.5)
    if len(dh) < 2 or len(dv) < 2:
        return None, ()
    gx0, gx1 = min(dv), max(dv)
    gy0, gy1 = min(dh), max(dh)
    if h_spans:
        gx0 = min(gx0, float(min(s[0] for s in h_spans)))
        gx1 = max(gx1, float(max(s[1] for s in h_spans)))
    if v_spans:
        gy0 = min(gy0, float(min(s[0] for s in v_spans)))
        gy1 = max(gy1, float(max(s[1] for s in v_spans)))
    gw, gh = gx1 - gx0, gy1 - gy0
    if gw < 0.20 * cw or gh < 0.12 * ch:
        return None, ()
    aspect = gw / max(1.0, gh)
    if not (1.3 <= aspect <= 7.5):
        return None, ()

    uw, uh = _upright_dims(orig_w, orig_h, rot)
    sx, sy = uw / float(sw), uh / float(sh)
    bbox = ((cx0 + gx0) * sx, (cy0 + gy0) * sy, (cx0 + gx1) * sx, (cy0 + gy1) * sy)
    v_lines = tuple((cx0 + vx) * sx for vx in dv)
    return bbox, v_lines


def _detect_stamp_orientation_and_bbox(
    words: Sequence[WordBox],
    w: float,
    h: float,
    *,
    grid_finder: Any = None,
) -> tuple[int, tuple[str, ...], tuple[float, float, float, float] | None, tuple[float, ...]]:
    """Определяет поворот (0/90/180/270) по компактному углу (`x0>=0.45*uw, y0>=0.72*uh`) + сетке."""
    best_rot, best_names, best_hits = 0, (), []
    best_grid: tuple[float, float, float, float] | None = None
    best_v_lines: tuple[float, ...] = ()
    core_names = {n for n, _ in _ESKD_CORE_ANCHORS}

    for rot in (0, 180, 90, 270):
        uw, uh = _upright_dims(w, h, rot)
        u_words = sorted(
            (WordBox(*_to_upright((wb.x0, wb.y0, wb.x1, wb.y1), w, h, rot), wb.text) for wb in words),
            key=lambda item: (item.yc, item.x0),
        )
        corner = [wb for wb in u_words if wb.x0 >= 0.45 * uw and wb.y0 >= 0.72 * uh]
        matched = _match_anchor_names(corner)
        distinct = tuple(dict.fromkeys(name for name, _, _ in matched if name in core_names))
        if len(distinct) < 2:
            continue
        grid_bbox, v_lines = grid_finder(rot) if callable(grid_finder) else (None, ())
        if grid_finder is not None and grid_bbox is None:
            continue
        if len(distinct) > len(best_names) or (grid_bbox is not None and best_grid is None):
            best_rot, best_names, best_hits = rot, distinct, matched
            best_grid, best_v_lines = grid_bbox, v_lines

    if len(best_names) < 2 or not best_hits:
        return 0, (), None, ()
    uw, uh = _upright_dims(w, h, best_rot)
    if best_grid is not None:
        return best_rot, best_names, (best_grid[0], best_grid[1], uw, uh), best_v_lines
    left_pool = [wb for _, wb, is_role in best_hits if is_role] or [wb for _, wb, _ in best_hits]
    med_h = statistics.median(wb.h for _, wb, _ in best_hits)
    sx0 = max(0.0, min(wb.x0 for wb in left_pool) - 0.04 * uw)
    sy0 = max(0.0, min(wb.y0 for _, wb, _ in best_hits) - max(0.02 * uh, 1.5 * med_h))
    return best_rot, best_names, (sx0, sy0, uw, uh), ()


def compute_edge_density(image: Image.Image) -> float:
    """Доля контурных пикселей через `PIL.ImageFilter.FIND_EDGES`."""
    gray = image.convert("L")
    longest = max(gray.size)
    if longest > 1000:
        s = 1000.0 / float(longest)
        gray = gray.resize((max(1, int(gray.width * s)), max(1, int(gray.height * s))), Image.BILINEAR)
    edges = gray.filter(ImageFilter.FIND_EDGES)
    strong = sum(edges.histogram()[_RASTER_EDGE_THRESHOLD + 1 :])
    return float(strong) / float(max(1, edges.width * edges.height))


def _words_from_fitz_page(page: Any) -> list[WordBox]:
    return [
        WordBox(float(w[0]), float(w[1]), float(w[2]), float(w[3]), str(w[4]))
        for w in (page.get_text("words") or [])
        if str(w[4] or "").strip()
    ]


def _words_from_ocr_data(ocr_data: dict[str, list[Any]]) -> list[WordBox]:
    words: list[WordBox] = []
    texts, confs = ocr_data.get("text") or [], ocr_data.get("conf") or []
    ls, ts, ws, hs = ocr_data.get("left") or [], ocr_data.get("top") or [], ocr_data.get("width") or [], ocr_data.get("height") or []
    for i, raw in enumerate(texts):
        txt = str(raw or "").strip()
        if not txt:
            continue
        try:
            if float(confs[i]) < 0:
                continue
        except (IndexError, TypeError, ValueError):
            continue
        x0, y0 = float(ls[i]), float(ts[i])
        words.append(WordBox(x0, y0, x0 + max(1.0, float(ws[i])), y0 + max(1.0, float(hs[i])), txt))
    return words


def classify_vector_drawing_page(page: Any) -> DrawingClassification:
    """Классифицирует векторную страницу PDF по числу линий и штампу ГОСТ 2.104."""
    rect = getattr(page, "rect", None)
    w = max(1.0, float(rect.width)) if rect else 595.0
    h = max(1.0, float(rect.height)) if rect else 842.0
    try:
        drawings = list(page.get_drawings() or [])
    except Exception:  # noqa: BLE001
        drawings = []
    drawings_count = len(drawings)
    primitives_count = sum(max(1, len(d.get("items") or ())) for d in drawings) if drawings else 0

    words = _words_from_fitz_page(page)
    text_ratio = min(1.0, sum(max(0.0, (wb.x1 - wb.x0) * (wb.y1 - wb.y0)) for wb in words) / (w * h))
    has_paths = drawings_count >= _DRAWING_MIN_PATHS or primitives_count >= _DRAWING_MIN_PATHS
    if not has_paths or text_ratio > _DRAWING_MAX_TEXT_RATIO or len(words) > _DRAWING_MAX_WORDS:
        return DrawingClassification(is_drawing=False, drawings_count=drawings_count, text_area_ratio=text_ratio)

    rot, anchors, u_bbox, v_lines = _detect_stamp_orientation_and_bbox(
        words, w, h, grid_finder=lambda r: _detect_vector_corner_grid(drawings, w, h, r),
    )
    if len(anchors) < 2 or u_bbox is None:
        return DrawingClassification(is_drawing=False, drawings_count=drawings_count, text_area_ratio=text_ratio, stamp_anchors=anchors)

    uw, uh = _upright_dims(w, h, rot)
    return DrawingClassification(
        is_drawing=True, rotation=rot, stamp_bbox=_from_upright(u_bbox, w, h, rot),
        upright_stamp_bbox=u_bbox, upright_size=(uw, uh), drawings_count=drawings_count,
        text_area_ratio=text_ratio, stamp_anchors=anchors, stamp_v_lines=v_lines,
    )


def classify_raster_drawing_page(
    image: Image.Image,
    *,
    ocr_data: dict[str, list[Any]] | None = None,
    ocr_words: Sequence[WordBox] | None = None,
    ocr_size: tuple[float, float] | None = None,
) -> DrawingClassification:
    """Классифицирует растр/скан/фото по `FIND_EDGES`, сетке в углу и >=2 якорям ГОСТ."""
    edge_density = compute_edge_density(image)
    if edge_density < _RASTER_MIN_EDGE_DENSITY:
        return DrawingClassification(is_drawing=False, edge_density=edge_density)
    words = list(ocr_words) if ocr_words is not None else (_words_from_ocr_data(ocr_data) if ocr_data else [])
    if not words:
        return DrawingClassification(is_drawing=False, edge_density=edge_density)

    w, h = ocr_size if ocr_size is not None else (float(image.width), float(image.height))
    w_eff, h_eff = max(1.0, w), max(1.0, h)
    text_ratio = min(1.0, sum(max(0.0, (wb.x1 - wb.x0) * (wb.y1 - wb.y0)) for wb in words) / (w_eff * h_eff))
    if text_ratio > _DRAWING_MAX_TEXT_RATIO or len(words) > _DRAWING_MAX_WORDS:
        return DrawingClassification(is_drawing=False, edge_density=edge_density, text_area_ratio=text_ratio)

    rot, anchors, u_bbox, v_lines = _detect_stamp_orientation_and_bbox(
        words, w_eff, h_eff, grid_finder=lambda r: _detect_raster_corner_grid(image, r, w_eff, h_eff),
    )
    if len(anchors) < 2 or u_bbox is None:
        return DrawingClassification(is_drawing=False, edge_density=edge_density, text_area_ratio=text_ratio, stamp_anchors=anchors)

    uw, uh = _upright_dims(w_eff, h_eff, rot)
    return DrawingClassification(
        is_drawing=True, rotation=rot, stamp_bbox=_from_upright(u_bbox, w_eff, h_eff, rot),
        upright_stamp_bbox=u_bbox, upright_size=(uw, uh), edge_density=edge_density,
        text_area_ratio=text_ratio, stamp_anchors=anchors, stamp_v_lines=v_lines,
    )


def classify_drawing_page(
    target: Any,
    *,
    ocr_data: dict[str, list[Any]] | None = None,
    ocr_words: Sequence[WordBox] | None = None,
    ocr_size: tuple[float, float] | None = None,
) -> DrawingClassification:
    """Универсальный вход классификации для vector PDF `page` или `PIL.Image`."""
    if isinstance(target, Image.Image):
        return classify_raster_drawing_page(target, ocr_data=ocr_data, ocr_words=ocr_words, ocr_size=ocr_size)
    return classify_vector_drawing_page(target)
