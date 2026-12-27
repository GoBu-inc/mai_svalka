"""Обезличивание OOXML (DOCX / XLSX / PPTX) и встроенных SVG (CORE-106, Фаза F.2)."""
from __future__ import annotations

import io
import re
import zipfile
from xml.etree import ElementTree as ET

from .image_redactor import _sanitize_image_bytes
from .models import (
    ZIP_MAX_ENTRIES, ZIP_MAX_RATIO, ZIP_MAX_UNCOMPRESSED_BYTES,
    SanitizeResult, _IMAGE_EXTS, _clean_ext, _ext_of, _mime_for, pkg_attr,
)
from .text_shield import (
    SanitizeContext, _LOCAL_PATH_RE, _core_sanitize_title,
    _detect_residual_pii, _is_official_url, _sanitize_text_strict,
)

_XXE_RE = re.compile(rb"<!(?:DOCTYPE|ENTITY)\b", re.IGNORECASE)
_EXCEL_HDR_CODE_RE = re.compile(r'(&(?:"[^"]*"|[LCRPBDFTNAZ]|\d+))')

_OOXML_MAIN = "http://schemas.openxmlformats.org"
_W_NS, _A_NS, _P_NS = f"{_OOXML_MAIN}/wordprocessingml/2006/main", f"{_OOXML_MAIN}/drawingml/2006/main", f"{_OOXML_MAIN}/presentationml/2006/main"
_C_NS, _M_NS, _R_NS = f"{_OOXML_MAIN}/drawingml/2006/chart", f"{_OOXML_MAIN}/officeDocument/2006/math", f"{_OOXML_MAIN}/officeDocument/2006/relationships"
_X_NS, _CP_NS = f"{_OOXML_MAIN}/spreadsheetml/2006/main", f"{_OOXML_MAIN}/package/2006/metadata/core-properties"
_DC_NS, _DCTERMS_NS = "http://purl.org/dc/elements/1.1/", "http://purl.org/dc/terms/"
for _p, _u in (
    ("w", _W_NS), ("a", _A_NS), ("p", _P_NS), ("c", _C_NS), ("m", _M_NS), ("r", _R_NS),
    ("cp", _CP_NS), ("dc", _DC_NS), ("dcterms", _DCTERMS_NS), ("vt", f"{_OOXML_MAIN}/officeDocument/2006/docPropsVTypes"),
    ("xsi", "http://www.w3.org/2001/XMLSchema-instance"),
    ("wp", f"{_OOXML_MAIN}/drawingml/2006/wordprocessingDrawing"),
    ("pic", f"{_OOXML_MAIN}/drawingml/2006/picture"),
):
    ET.register_namespace(_p, _u)

_OMML_TAGS = frozenset({f"{{{_M_NS}}}oMath", f"{{{_M_NS}}}oMathPara"})
_XLSX_HF_TAGS = tuple(f"{{{_X_NS}}}{t}" for t in ("oddHeader", "evenHeader", "firstHeader", "oddFooter", "evenFooter", "firstFooter"))
_DROP_OOXML_EXACT = frozenset({"docProps/custom.xml", "word/people.xml", "ppt/commentAuthors.xml"})
_DROP_OOXML_PREFIXES = ("customXml/", "xl/threadedComments/", "xl/persons/", "ppt/comments/", "ppt/notesSlides/")
_DROP_OOXML_PATTERNS = (re.compile(r"^word/comments[^/]*\.xml$", re.I), re.compile(r"^xl/comments[^/]*\.xml$", re.I))


def _ooxml_fail(ext: str, note: str, *, status: str = "failed", residual: list[str] | None = None, redactions: int = 0) -> SanitizeResult:
    return SanitizeResult(ok=False, status=status, clean_bytes=None, ext=ext, mime_type=_mime_for(ext), note=note, residual_pii=residual or [], redactions_count=redactions)


def _check_zip_safety(infos: list[zipfile.ZipInfo]) -> str | None:
    if len(infos) > ZIP_MAX_ENTRIES:
        return "zip_bomb_entries"
    total_size = 0
    for info in infos:
        name = info.filename.replace("\\", "/")
        if name.startswith("/") or ".." in name.split("/"):
            return "zip_path_traversal"
        low = name.lower()
        if "vbaproject.bin" in low or ("/embeddings/" in low and not low.endswith("/")):
            return "macro_or_embedded"
        size, comp = max(0, int(info.file_size)), max(1, int(info.compress_size))
        total_size += size
        if total_size > ZIP_MAX_UNCOMPRESSED_BYTES:
            return "zip_bomb_size"
        if size > 1024 and (size / comp) > ZIP_MAX_RATIO:
            return "zip_bomb_ratio"
    return None


def _should_drop_ooxml_part(name: str) -> bool:
    norm = name.replace("\\", "/").lstrip("/")
    return norm in _DROP_OOXML_EXACT or any(norm.startswith(p) for p in _DROP_OOXML_PREFIXES) or any(p.match(norm) for p in _DROP_OOXML_PATTERNS)


def _clean_core_xml(*, title: str = "") -> bytes:
    root = ET.Element(f"{{{_CP_NS}}}coreProperties")
    ET.SubElement(root, f"{{{_DC_NS}}}title").text = _core_sanitize_title(title) if title else "Учебный материал"
    for tag in (f"{{{_DC_NS}}}creator", f"{{{_CP_NS}}}lastModifiedBy", f"{{{_DC_NS}}}description", f"{{{_DC_NS}}}subject", f"{{{_CP_NS}}}keywords"):
        ET.SubElement(root, tag).text = ""
    return ET.tostring(root, encoding="utf-8", xml_declaration=True)


def _clean_app_xml(xml_bytes: bytes) -> bytes:
    root = ET.fromstring(xml_bytes)
    for el in root.iter():
        if (el.tag.split("}")[-1] if "}" in el.tag else el.tag) in {"Company", "Manager", "Template", "HyperlinkBase"}:
            el.text = ""
    return ET.tostring(root, encoding="utf-8", xml_declaration=True)


def _clean_content_types(xml_bytes: bytes, dropped: set[str]) -> bytes:
    root = ET.fromstring(xml_bytes)
    dropped_norm = {d.replace("\\", "/").lstrip("/").lower() for d in dropped}
    for child in list(root):
        if (child.tag.split("}")[-1] if "}" in child.tag else child.tag) == "Override" and (child.attrib.get("PartName") or "").replace("\\", "/").lstrip("/").lower() in dropped_norm:
            root.remove(child)
    return ET.tostring(root, encoding="utf-8", xml_declaration=True)


def _resolve_rel_target(rels_path: str, target: str) -> str:
    t = target.replace("\\", "/")
    if t.startswith("/"):
        return t.lstrip("/")
    base = rels_path.replace("\\", "/")
    parent = "" if base == "_rels/.rels" else base.split("/_rels/", 1)[0]
    parts: list[str] = []
    for p in (f"{parent}/{t}" if parent else t).split("/"):
        if p == ".." and parts:
            parts.pop()
        elif p not in ("", ".", ".."):
            parts.append(p)
    return "/".join(parts)


def _clean_rels_xml(rels_path: str, xml_bytes: bytes, dropped: set[str], *, anonymous: bool) -> tuple[bytes, int]:
    root = ET.fromstring(xml_bytes)
    dropped_norm = {d.replace("\\", "/").lstrip("/").lower() for d in dropped}
    redactions = 0
    for child in list(root):
        if (child.tag.split("}")[-1] if "}" in child.tag else child.tag) != "Relationship":
            continue
        target, mode, rel_type = child.attrib.get("Target") or "", (child.attrib.get("TargetMode") or "").lower(), (child.attrib.get("Type") or "").lower()
        if any(k in rel_type for k in ("custom-properties", "comments", "people", "notesslide", "customxml")):
            root.remove(child)
            redactions += 1
        elif (mode == "external" and (_LOCAL_PATH_RE.search(target) or (anonymous and not _is_official_url(target)))) or _LOCAL_PATH_RE.search(target):
            child.attrib["Target"] = ""
            redactions += 1
        elif mode != "external" and _resolve_rel_target(rels_path, target).lower() in dropped_norm:
            root.remove(child)
            redactions += 1
    return ET.tostring(root, encoding="utf-8", xml_declaration=True), redactions


def _strip_docx_revisions(root: ET.Element) -> int:
    w_del, w_move, w_ins = f"{{{_W_NS}}}del", f"{{{_W_NS}}}moveFrom", f"{{{_W_NS}}}ins"
    w_cmt = frozenset({f"{{{_W_NS}}}commentRangeStart", f"{{{_W_NS}}}commentRangeEnd", f"{{{_W_NS}}}commentReference"})
    removed = 0

    def _walk(parent: ET.Element) -> None:
        nonlocal removed
        idx = 0
        while idx < len(parent):
            ch = parent[idx]
            if ch.tag in (w_del, w_move) or ch.tag in w_cmt:
                parent.remove(ch)
                removed += 1
                continue
            if ch.tag == w_ins:
                grand = list(ch)
                parent.remove(ch)
                for off, item in enumerate(grand):
                    parent.insert(idx + off, item)
                removed += 1
                continue
            for attr in list(ch.attrib):
                if (attr.split("}")[-1] if "}" in attr else attr) in ("author", "initials", "date"):
                    del ch.attrib[attr]
            _walk(ch)
            idx += 1

    _walk(root)
    return removed


def _collect_text_segments(elem: ET.Element, target_tag: str) -> list[list[ET.Element]]:
    segments, current = [], []

    def _visit(node: ET.Element) -> None:
        nonlocal current
        if node.tag in _OMML_TAGS:
            if current:
                segments.append(current)
                current = []
            return
        if node.tag == target_tag:
            current.append(node)
            return
        for child in node:
            _visit(child)

    _visit(elem)
    if current:
        segments.append(current)
    return segments


def _sanitize_ooxml_text_container(
    container: ET.Element, text_tag: str, *, owner_login: str = "", repo_name: str = "", context: SanitizeContext | None = None,
) -> int:
    sanitize_fn = pkg_attr("_sanitize_text_strict", _sanitize_text_strict)
    redactions = 0
    for seg in _collect_text_segments(container, text_tag):
        joined = "".join(n.text or "" for n in seg)
        if not joined.strip():
            continue
        if (cleaned := sanitize_fn(joined, owner_login=owner_login, repo_name=repo_name, body_mode=True, context=context)) != joined:
            seg[0].text = cleaned
            seg[0].set("{http://www.w3.org/XML/1998/namespace}space", "preserve")
            for extra in seg[1:]:
                extra.text = ""
            redactions += 1
    return redactions


def _iter_chart_scalar_nodes(root: ET.Element):
    for c_t in root.iter(f"{{{_C_NS}}}t"):
        yield c_t
    for p_tag in (f"{{{_C_NS}}}tx", f"{{{_C_NS}}}strCache"):
        for parent in root.iter(p_tag):
            yield from parent.iter(f"{{{_C_NS}}}v")


def _sanitize_drawing_and_chart_xml(root: ET.Element, *, owner_login: str, repo_name: str, ctx: SanitizeContext) -> tuple[int, bool]:
    sanitize_fn = pkg_attr("_sanitize_text_strict", _sanitize_text_strict)
    redactions, changed = 0, False
    for p in root.iter(f"{{{_A_NS}}}p"):
        if (r := _sanitize_ooxml_text_container(p, f"{{{_A_NS}}}t", owner_login=owner_login, repo_name=repo_name, context=ctx)):
            redactions, changed = redactions + r, True
    for node in _iter_chart_scalar_nodes(root):
        if node.text and node.text.strip() and (cln := sanitize_fn(node.text, owner_login=owner_login, repo_name=repo_name, body_mode=True, context=ctx)) != node.text:
            node.text, redactions, changed = cln, redactions + 1, True
    return redactions, changed


def _sanitize_excel_hf_text(raw: str, *, owner_login: str, repo_name: str, ctx: SanitizeContext) -> str:
    sanitize_fn = pkg_attr("_sanitize_text_strict", _sanitize_text_strict)
    parts = _EXCEL_HDR_CODE_RE.split(raw)
    for idx in range(0, len(parts), 2):
        if parts[idx].strip():
            parts[idx] = sanitize_fn(parts[idx], owner_login=owner_login, repo_name=repo_name, body_mode=True, context=ctx)
    return "".join(parts)


def _extract_all_ooxml_text(zip_bytes: bytes, ext: str) -> str:
    parts: list[str] = []
    with zipfile.ZipFile(io.BytesIO(zip_bytes)) as zf:
        for name in zf.namelist():
            norm = name.replace("\\", "/")
            low = norm.lower()
            if not low.endswith(".xml") or low.startswith("docprops/") or norm == "[Content_Types].xml" or low.endswith(("/settings.xml", "/styles.xml")):
                continue
            try:
                root = ET.fromstring(zf.read(name))
            except ET.ParseError:
                continue
            if ext in ("docx", "pptx"):
                t_tag, p_tag = (f"{{{_W_NS}}}t", f"{{{_W_NS}}}p") if ext == "docx" else (f"{{{_A_NS}}}t", f"{{{_A_NS}}}p")
                for p in root.iter(p_tag):
                    parts.extend(s for seg in _collect_text_segments(p, t_tag) if (s := "".join(n.text or "" for n in seg)).strip())
            elif ext == "xlsx":
                t_tag = f"{{{_X_NS}}}t"
                if low == "xl/sharedstrings.xml":
                    parts.extend(s for si in root.iter(f"{{{_X_NS}}}si") if (s := "".join(n.text or "" for n in si.iter(t_tag))).strip())
                elif low.startswith("xl/worksheets/"):
                    parts.extend(s for is_el in root.iter(f"{{{_X_NS}}}is") if (s := "".join(n.text or "" for n in is_el.iter(t_tag))).strip())
                    for hf_tag in _XLSX_HF_TAGS:
                        parts.extend(_EXCEL_HDR_CODE_RE.sub(" ", hf.text) for hf in root.iter(hf_tag) if hf.text and hf.text.strip())
                    for c_el in root.iter(f"{{{_X_NS}}}c"):
                        if (f_el := c_el.find(f"{{{_X_NS}}}f")) is not None and f_el.text and f_el.text.strip():
                            parts.append(f_el.text)
                        if c_el.attrib.get("t") == "str" and (v := c_el.find(f"{{{_X_NS}}}v")) is not None and v.text and v.text.strip():
                            parts.append(v.text)
                elif low == "xl/workbook.xml":
                    parts.extend(s.attrib["name"] for s in root.iter(f"{{{_X_NS}}}sheet") if s.attrib.get("name"))
            if "/drawings/drawing" in low or "/charts/chart" in low or "/diagrams/data" in low:
                for p in root.iter(f"{{{_A_NS}}}p"):
                    parts.extend(s for seg in _collect_text_segments(p, f"{{{_A_NS}}}t") if (s := "".join(n.text or "" for n in seg)).strip())
                parts.extend(n.text for n in _iter_chart_scalar_nodes(root) if n.text and n.text.strip())
    return "\n".join(parts)


def _sanitize_svg_bytes(data: bytes, *, owner_login: str = "", repo_name: str = "") -> tuple[bytes | None, int, list[str], str]:
    """XXE-безопасная санитизация `/media/*.svg`: сносит `<script>`/`<foreignObject>`/`on*` и ПДн."""
    if _XXE_RE.search(data):
        return None, 0, [], "xxe_blocked"
    try:
        root = ET.fromstring(data)
    except ET.ParseError:
        return None, 0, [], "invalid_svg"
    sanitize_fn, residual_fn = pkg_attr("_sanitize_text_strict", _sanitize_text_strict), pkg_attr("_detect_residual_pii", _detect_residual_pii)
    redactions, ctx = 0, SanitizeContext(body_mode=True)

    def _strip(parent: ET.Element) -> None:
        nonlocal redactions
        for attr in list(parent.attrib):
            la, val = attr.split("}")[-1].lower(), str(parent.attrib.get(attr) or "")
            if la.startswith("on") or (la == "href" and "javascript:" in val.lower()):
                del parent.attrib[attr]
                redactions += 1
        for child in list(parent):
            if child.tag.split("}")[-1].lower() in ("script", "foreignobject"):
                parent.remove(child)
                redactions += 1
            else:
                _strip(child)

    _strip(root)
    for el in root.iter():
        if el.tag.split("}")[-1].lower() in ("text", "tspan", "title", "desc"):
            for node in el.iter():
                for attr_name in ("text", "tail"):
                    if (rv := getattr(node, attr_name)) and rv.strip() and (cln := sanitize_fn(rv, owner_login=owner_login, repo_name=repo_name, body_mode=True, context=ctx)) != rv:
                        setattr(node, attr_name, cln)
                        redactions += 1
    out_bytes = ET.tostring(root, encoding="utf-8", xml_declaration=True)
    residual = residual_fn("\n".join(t.strip() for t in root.itertext() if t and t.strip()), owner_login=owner_login, repo_name=repo_name, body_mode=True)
    return (None, redactions, residual, "residual_pii") if residual else (out_bytes, redactions, [], "")


def _sanitize_ooxml_xml_part(low: str, payload: bytes, clean_ext: str, *, owner_login: str, repo_name: str) -> tuple[bytes, int]:
    root = ET.fromstring(payload)
    redactions, changed, ctx = 0, False, SanitizeContext(body_mode=True)
    sanitize_fn = pkg_attr("_sanitize_text_strict", _sanitize_text_strict)
    if clean_ext == "docx" and (low == "word/document.xml" or re.match(r"^word/(?:header|footer|footnotes|endnotes)[^/]*\.xml$", low)):
        if (rev := _strip_docx_revisions(root)):
            redactions, changed = redactions + rev, True
        for p in root.iter(f"{{{_W_NS}}}p"):
            if (r := _sanitize_ooxml_text_container(p, f"{{{_W_NS}}}t", owner_login=owner_login, repo_name=repo_name, context=ctx)):
                redactions, changed = redactions + r, True
    elif clean_ext == "pptx" and re.match(r"^ppt/(?:slides/slide|slideLayouts/slideLayout|slideMasters/slideMaster)[^/]*\.xml$", low):
        for p in root.iter(f"{{{_A_NS}}}p"):
            if (r := _sanitize_ooxml_text_container(p, f"{{{_A_NS}}}t", owner_login=owner_login, repo_name=repo_name, context=ctx)):
                redactions, changed = redactions + r, True
    elif (clean_ext == "docx" and re.match(r"^word/(?:diagrams/data|charts/chart)[^/]*\.xml$", low)) or (
        clean_ext == "pptx" and re.match(r"^ppt/(?:diagrams/data|charts/chart)[^/]*\.xml$", low)
    ):
        r, ch = _sanitize_drawing_and_chart_xml(root, owner_login=owner_login, repo_name=repo_name, ctx=ctx)
        redactions, changed = redactions + r, changed or ch
    elif clean_ext == "xlsx":
        if low == "xl/sharedstrings.xml":
            for si in root.iter(f"{{{_X_NS}}}si"):
                if (r := _sanitize_ooxml_text_container(si, f"{{{_X_NS}}}t", owner_login=owner_login, repo_name=repo_name, context=ctx)):
                    redactions, changed = redactions + r, True
        elif low.startswith("xl/worksheets/"):
            for is_el in root.iter(f"{{{_X_NS}}}is"):
                if (r := _sanitize_ooxml_text_container(is_el, f"{{{_X_NS}}}t", owner_login=owner_login, repo_name=repo_name, context=ctx)):
                    redactions, changed = redactions + r, True
            for hf_tag in _XLSX_HF_TAGS:
                for hf in root.iter(hf_tag):
                    if hf.text and hf.text.strip() and (chf := _sanitize_excel_hf_text(hf.text, owner_login=owner_login, repo_name=repo_name, ctx=ctx)) != hf.text:
                        hf.text, redactions, changed = chf, redactions + 1, True
            for c_el in root.iter(f"{{{_X_NS}}}c"):
                if (f_el := c_el.find(f"{{{_X_NS}}}f")) is not None and f_el.text and f_el.text.strip():
                    if (cf := sanitize_fn(f_el.text, owner_login=owner_login, repo_name=repo_name, body_mode=True, context=ctx)) != f_el.text:
                        f_el.text, redactions, changed = cf, redactions + 1, True
                if c_el.attrib.get("t") == "str" and (v := c_el.find(f"{{{_X_NS}}}v")) is not None and v.text and v.text.strip():
                    if (cv := sanitize_fn(v.text, owner_login=owner_login, repo_name=repo_name, body_mode=True, context=ctx)) != v.text:
                        v.text, redactions, changed = cv, redactions + 1, True
        elif low == "xl/workbook.xml":
            for sheet in root.iter(f"{{{_X_NS}}}sheet"):
                sn = sheet.attrib.get("name") or ""
                if (sc := sanitize_fn(sn, owner_login=owner_login, repo_name=repo_name, body_mode=True, context=ctx)) != sn:
                    sheet.attrib["name"], redactions, changed = sc, redactions + 1, True
        elif re.match(r"^xl/(?:drawings/drawing|charts/chart)[^/]*\.xml$", low):
            r, ch = _sanitize_drawing_and_chart_xml(root, owner_login=owner_login, repo_name=repo_name, ctx=ctx)
            redactions, changed = redactions + r, changed or ch
    return (ET.tostring(root, encoding="utf-8", xml_declaration=True) if changed else payload), redactions


def _sanitize_ooxml_bytes(
    data: bytes, ext: str, *, title: str = "", anonymous: bool = True,
    official_source: bool = False, owner_login: str = "", repo_name: str = "",
) -> SanitizeResult:
    clean_ext = _clean_ext(ext)
    if clean_ext in ("docm", "xlsm", "pptm"):
        return _ooxml_fail(clean_ext, "macro_or_embedded", status="manual_review")
    try:
        src = zipfile.ZipFile(io.BytesIO(data))
    except (zipfile.BadZipFile, OSError):
        return _ooxml_fail(clean_ext, "corrupted_zip")

    redactions, dropped, raw_parts = 0, set(), {}
    try:
        if (err := _check_zip_safety(src.infolist())):
            return _ooxml_fail(clean_ext, err, status=("manual_review" if err == "macro_or_embedded" else "failed"))
        for info in src.infolist():
            norm, payload = info.filename.replace("\\", "/"), src.read(info.filename)
            if norm.lower().endswith((".xml", ".rels", ".svg")) and _XXE_RE.search(payload):
                return _ooxml_fail(clean_ext, "xxe_blocked")
            if _should_drop_ooxml_part(norm):
                dropped.add(norm)
                redactions += 1
            else:
                raw_parts[norm] = payload
    finally:
        src.close()

    out_buf = io.BytesIO()
    with zipfile.ZipFile(out_buf, "w", zipfile.ZIP_DEFLATED) as dst:
        for norm, payload in raw_parts.items():
            low = norm.lower()
            if low == "docprops/core.xml":
                payload = _clean_core_xml(title=title)
            elif low == "docprops/app.xml":
                try:
                    payload = _clean_app_xml(payload)
                except ET.ParseError:
                    pass
            elif norm == "[Content_Types].xml":
                payload = _clean_content_types(payload, dropped)
            elif low.endswith(".rels"):
                payload, rc = _clean_rels_xml(norm, payload, dropped, anonymous=anonymous and not official_source)
                redactions += rc
            elif low == "word/settings.xml":
                try:
                    r_set = ET.fromstring(payload)
                    for tr in list(r_set.findall(f"{{{_W_NS}}}trackRevisions")):
                        r_set.remove(tr)
                        redactions += 1
                    payload = ET.tostring(r_set, encoding="utf-8", xml_declaration=True)
                except ET.ParseError:
                    pass
            elif anonymous and not official_source and "/media/" in low:
                m_ext = _ext_of(norm)
                if m_ext in _IMAGE_EXTS:
                    res = _sanitize_image_bytes(payload, m_ext, anonymous=True, official_source=False, owner_login=owner_login, repo_name=repo_name)
                    if not res.ok or res.clean_bytes is None:
                        return _ooxml_fail(clean_ext, f"media:{res.note}", status=res.status, residual=res.residual_pii)
                    payload, redactions = res.clean_bytes, redactions + res.redactions_count
                elif m_ext == ".svg":
                    sb, sr, sres, snote = _sanitize_svg_bytes(payload, owner_login=owner_login, repo_name=repo_name)
                    redactions += sr
                    if sb is None:
                        return _ooxml_fail(clean_ext, f"media:{snote}", residual=sres, redactions=redactions)
                    payload = sb
            elif anonymous and not official_source and low.endswith(".xml"):
                try:
                    payload, rx = _sanitize_ooxml_xml_part(low, payload, clean_ext, owner_login=owner_login, repo_name=repo_name)
                    redactions += rx
                except ET.ParseError:
                    return _ooxml_fail(clean_ext, "invalid_xml")
            dst.writestr(norm, payload)

    clean_bytes = out_buf.getvalue()
    try:
        with zipfile.ZipFile(io.BytesIO(clean_bytes)) as zcheck:
            if (bad_entry := zcheck.testzip()) is not None:
                return _ooxml_fail(clean_ext, f"corrupted_output:{bad_entry}")
    except (zipfile.BadZipFile, OSError):
        return _ooxml_fail(clean_ext, "corrupted_output")
    if official_source and not anonymous:
        return SanitizeResult(ok=True, status="skipped_official", clean_bytes=clean_bytes, ext=clean_ext, mime_type=_mime_for(clean_ext), redactions_count=redactions)
    if (residual := pkg_attr("_detect_residual_pii", _detect_residual_pii)(_extract_all_ooxml_text(clean_bytes, clean_ext), owner_login=owner_login, repo_name=repo_name, body_mode=True)):
        return _ooxml_fail(clean_ext, "residual_pii", residual=residual, redactions=redactions)
    return SanitizeResult(ok=True, status="clean", clean_bytes=clean_bytes, ext=clean_ext, mime_type=_mime_for(clean_ext), redactions_count=redactions)
