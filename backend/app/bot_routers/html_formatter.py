"""Форматирование и санитизация HTML-сообщений Telegram-бота (Фаза F.5)."""
from __future__ import annotations

import html
import logging
import re
from typing import Any

from aiogram import types
from aiogram.exceptions import TelegramBadRequest
from aiogram.types import InlineKeyboardMarkup

logger = logging.getLogger(__name__)

#: Лимит Telegram на длину текста сообщения — держим запас под теги/кнопки.
MAX_MESSAGE_CHARS = 4000
MAX_TELEGRAM_TEXT = 4096

_BALANCED_TAGS = frozenset({"b", "i", "u", "s", "code", "pre", "a", "blockquote"})
_TAG_TOKEN_RE = re.compile(r"<(/?)([a-zA-Z]+)(\s+[^>]*)?>")
_MD_LINK_RE = re.compile(r"\[([^\]\n]+)\]\((https?://[^\s)\]]+)\)")
_MD_LINK_RESTORE_RE = re.compile(r"\[([^\]\n]+)\]\(\x01LINK(\d+)\x01\)")
_MD_TABLE_ROW_RE = re.compile(r"^\s*\|.+\|\s*$")
_MD_TABLE_SEP_RE = re.compile(r"^\s*\|[\s:|\-]+\|\s*$")

_LATEX_GREEK: dict[str, str] = {
    "alpha": "α",
    "beta": "β",
    "gamma": "γ",
    "delta": "δ",
    "epsilon": "ε",
    "varepsilon": "ε",
    "zeta": "ζ",
    "eta": "η",
    "theta": "θ",
    "vartheta": "ϑ",
    "iota": "ι",
    "kappa": "κ",
    "lambda": "λ",
    "mu": "μ",
    "nu": "ν",
    "xi": "ξ",
    "pi": "π",
    "rho": "ρ",
    "sigma": "σ",
    "tau": "τ",
    "upsilon": "υ",
    "phi": "φ",
    "varphi": "φ",
    "chi": "χ",
    "psi": "ψ",
    "omega": "ω",
    "Gamma": "Γ",
    "Delta": "Δ",
    "Theta": "Θ",
    "Lambda": "Λ",
    "Xi": "Ξ",
    "Pi": "Π",
    "Sigma": "Σ",
    "Upsilon": "Υ",
    "Phi": "Φ",
    "Psi": "Ψ",
    "Omega": "Ω",
}

_LATEX_SYMBOLS: dict[str, str] = {
    "int": "∫",
    "iint": "∬",
    "iiint": "∭",
    "oint": "∮",
    "sum": "∑",
    "prod": "∏",
    "sqrt": "√",
    "leq": "≤",
    "le": "≤",
    "geq": "≥",
    "ge": "≥",
    "neq": "≠",
    "ne": "≠",
    "approx": "≈",
    "equiv": "≡",
    "sim": "∼",
    "infty": "∞",
    "cdot": "·",
    "times": "×",
    "div": "÷",
    "pm": "±",
    "mp": "∓",
    "rightarrow": "→",
    "to": "→",
    "leftarrow": "←",
    "leftrightarrow": "↔",
    "Rightarrow": "⇒",
    "Leftrightarrow": "⇔",
    "partial": "∂",
    "nabla": "∇",
    "forall": "∀",
    "exists": "∃",
    "in": "∈",
    "notin": "∉",
    "subset": "⊂",
    "subseteq": "⊆",
    "cup": "∪",
    "cap": "∩",
    "emptyset": "∅",
    "deg": "°",
    "circ": "∘",
    "ldots": "…",
    "cdots": "⋯",
}

_SUP_MAP = str.maketrans("0123456789+-=()ni", "⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻⁼⁽⁾ⁿⁱ")
_SUB_MAP = str.maketrans("0123456789+-=()aeox", "₀₁₂₃₄₅₆₇₈₉₊₋₌₍₎ₐₑₒₓ")


def clean_text(value: Any) -> str:
    """Строка без NUL-символов."""
    return str("" if value is None else value).replace("\x00", "")


def esc(value: Any) -> str:
    """Безопасный HTML: `<`, `>`, `&`, кавычки никогда не ломают `parse_mode`."""
    return html.escape(clean_text(value), quote=True)


def sanitize_display_text(value: Any) -> str:
    """Очищает заголовки/описания от технических артефактов и Markdown перед `esc()`."""
    raw = clean_text(value)
    if not raw.strip():
        return ""
    text = raw
    text = re.sub(r"/guillemotleft\.cyr", "«", text, flags=re.IGNORECASE)
    text = re.sub(r"/guillemotright\.cyr", "»", text, flags=re.IGNORECASE)
    text = re.sub(
        r"описание\s+изображения\s*\(deepseek\s+vision\)\s*[:\-—]*",
        " ",
        text,
        flags=re.IGNORECASE,
    )
    text = re.sub(r"\\linebreak", " ", text, flags=re.IGNORECASE)
    text = re.sub(r"\\fancyhead(?:\[[^\]]*\])?(?:\{[^}]*\})*[^\s]*", " ", text, flags=re.IGNORECASE)
    text = re.sub(r"\\renewcommand(?:\{[^}]*\})*[^\s]*", " ", text, flags=re.IGNORECASE)
    text = re.sub(r"\bnew_subject\b", " ", text, flags=re.IGNORECASE)

    # Убираем Markdown-шум из описаний и заголовков.
    text = re.sub(r"```[a-zA-Z0-9_+-]*\s*", " ", text)
    text = text.replace("```", " ")
    text = re.sub(r"`([^`\n]+)`", r"\1", text)
    text = _MD_LINK_RE.sub(r"\1", text)
    text = re.sub(r"(?m)^#{1,6}\s+", "", text)
    text = re.sub(r"(?m)^-{3,}\s*$", " ", text)
    text = re.sub(r"\*\*([^*\n]+)\*\*", r"\1", text)
    text = re.sub(r"__([^_\n]+)__", r"\1", text)
    text = re.sub(r"\*{2,}", "", text)

    lines = [re.sub(r"[ \t]+", " ", ln).strip() for ln in text.splitlines()]
    compact = "\n".join(ln for ln in lines if ln)
    return compact.strip(" \t\r\n·•|")


def clip(value: Any, limit: int = MAX_MESSAGE_CHARS) -> str:
    """Обрезка текста до лимита Telegram с многоточием."""
    text = clean_text(value)
    if len(text) <= limit:
        return text
    return text[: max(0, limit - 1)].rstrip() + "…"


def clip_field(value: Any, limit: int) -> str:
    """Обрезка поля ПЕРЕД экранированием (с многоточием и без разрыва `&...;`)."""
    text = clean_text(value).strip()
    if len(text) <= limit:
        return text
    cut = max(0, limit - 1)
    piece = text[:cut]
    amp = piece.rfind("&")
    if amp != -1 and ";" not in piece[amp:]:
        piece = piece[:amp]
    return piece.rstrip() + "…"


def strip_html_tags(text: str) -> str:
    """Преобразует HTML в безопасный plain text (для fallback при отказе Telegram)."""
    cleaned = re.sub(r"<[^>]+>", "", clean_text(text))
    return html.unescape(cleaned)


def _replace_frac(expr: str) -> str:
    """Преобразует простые LaTeX-дроби `\\frac{a}{b}` в `(a)/(b)`."""
    pattern = re.compile(r"\\frac\{([^{}]+)\}\{([^{}]+)\}")
    prev = expr
    for _ in range(4):
        updated = pattern.sub(r"(\1)/(\2)", prev)
        if updated == prev:
            break
        prev = updated
    return prev


def _convert_scripts(expr: str) -> str:
    def _sup(m: re.Match[str]) -> str:
        inner = m.group(1) if m.group(1) is not None else m.group(2)
        if inner and all(ch in "0123456789+-=()ni" for ch in inner):
            return inner.translate(_SUP_MAP)
        return f"^{inner}"

    def _sub(m: re.Match[str]) -> str:
        inner = m.group(1) if m.group(1) is not None else m.group(2)
        if inner and all(ch in "0123456789+-=()aeox" for ch in inner):
            return inner.translate(_SUB_MAP)
        return f"_{inner}"

    expr = re.sub(r"\^(?:\{([^{}]+)\}|([0-9ni]))", _sup, expr)
    expr = re.sub(r"_(?:\{([^{}]+)\}|([0-9aeox]))", _sub, expr)
    return expr


def latex_to_unicode(text: str) -> str:
    """Аккуратно переводит частую LaTeX-нотацию (формулы ИИ) в читаемый Unicode."""
    body = clean_text(text)
    if not body:
        return ""
    body = re.sub(r"\$\$([\s\S]*?)\$\$", lambda m: m.group(1).strip(), body)
    body = re.sub(r"\$([^$\n]+)\$", lambda m: m.group(1).strip(), body)
    body = re.sub(r"\\\[([\s\S]*?)\\\]", lambda m: m.group(1).strip(), body)
    body = re.sub(r"\\\(([\s\S]*?)\\\)", lambda m: m.group(1).strip(), body)
    body = body.replace(r"\,", " ").replace(r"\;", " ").replace(r"\quad", " ").replace(r"\qquad", " ")
    body = _replace_frac(body)

    for cmd, sym in _LATEX_SYMBOLS.items():
        body = re.sub(rf"\\{cmd}(?![a-zA-Z])", sym, body)
    for cmd, sym in _LATEX_GREEK.items():
        body = re.sub(rf"\\{cmd}(?![a-zA-Z])", sym, body)

    body = _convert_scripts(body)
    return body


def _format_md_table(lines: list[str]) -> str:
    rows: list[list[str]] = []
    for ln in lines:
        if _MD_TABLE_SEP_RE.match(ln):
            continue
        cells = [c.strip() for c in ln.strip().strip("|").split("|")]
        rows.append(cells)
    if not rows:
        return "\n".join(lines)
    cols = max(len(r) for r in rows)
    widths = [0] * cols
    for r in rows:
        for i, c in enumerate(r):
            widths[i] = max(widths[i], len(c))
    formatted_lines = [
        " | ".join((r[i] if i < len(r) else "").ljust(widths[i]) for i in range(cols)).rstrip()
        for r in rows
    ]
    return "<pre>" + "\n".join(formatted_lines) + "</pre>"


def _replace_md_tables(text: str, stash_fn) -> str:
    lines = text.splitlines()
    out: list[str] = []
    i = 0
    while i < len(lines):
        if (
            _MD_TABLE_ROW_RE.match(lines[i])
            and i + 1 < len(lines)
            and _MD_TABLE_SEP_RE.match(lines[i + 1])
        ):
            table_block = [lines[i], lines[i + 1]]
            i += 2
            while i < len(lines) and _MD_TABLE_ROW_RE.match(lines[i]):
                table_block.append(lines[i])
                i += 1
            out.append(stash_fn(_format_md_table(table_block)))
            continue
        out.append(lines[i])
        i += 1
    return "\n".join(out)


def md_to_tg_html(text: Any) -> str:
    """Преобразование Markdown/LaTeX ответа ИИ в безопасный Telegram HTML v2."""
    raw = clean_text(text).replace("\x01", "")
    if not raw:
        return ""
    safe = html.escape(raw, quote=True)

    placeholders: list[str] = []
    link_urls: list[str] = []

    def _stash(fragment: str) -> str:
        idx = len(placeholders)
        placeholders.append(fragment)
        return f"\x01CODE{idx}\x01"

    def _stash_link_url(match: re.Match[str]) -> str:
        idx = len(link_urls)
        link_urls.append(match.group(2))
        return f"[{match.group(1)}](\x01LINK{idx}\x01)"

    def _replace_fence(match: re.Match[str]) -> str:
        inner = match.group(1)
        if "\n" in inner:
            first, rest = inner.split("\n", 1)
            if re.fullmatch(r"[a-zA-Z0-9_+-]{1,20}", first.strip()):
                inner = rest
        return _stash(f"<pre>{inner.strip()}</pre>")

    safe = re.sub(r"```([\s\S]*?)```", _replace_fence, safe)
    safe = re.sub(r"`([^`\n]+)`", lambda m: _stash(f"<code>{m.group(1)}</code>"), safe)
    safe = _replace_md_tables(safe, _stash)
    safe = _MD_LINK_RE.sub(_stash_link_url, safe)

    safe = latex_to_unicode(safe)
    safe = re.sub(r"(?m)^#{1,6}\s+(.+)$", r"\n<b>\1</b>", safe)
    safe = re.sub(r"(?m)^-{3,}\s*$", "──────────", safe)
    safe = re.sub(r"\*\*([^*\n]+)\*\*", r"<b>\1</b>", safe)
    safe = re.sub(r"(?<![\w*])\*([^*\n]+)\*(?![\w*])", r"<i>\1</i>", safe)
    safe = re.sub(r"(?m)^-\s+", "• ", safe)
    safe = _MD_LINK_RESTORE_RE.sub(
        lambda m: f'<a href="{link_urls[int(m.group(2))]}">{m.group(1)}</a>', safe
    )

    for idx, fragment in enumerate(placeholders):
        safe = safe.replace(f"\x01CODE{idx}\x01", fragment)
    return safe.lstrip("\n")


def _update_tag_stack(chunk: str, stack: list[tuple[str, str]]) -> None:
    for m in _TAG_TOKEN_RE.finditer(chunk):
        is_close = bool(m.group(1))
        tag = m.group(2).lower()
        attrs = m.group(3) or ""
        if tag not in _BALANCED_TAGS:
            continue
        if not is_close:
            stack.append((tag, attrs))
        else:
            for idx in range(len(stack) - 1, -1, -1):
                if stack[idx][0] == tag:
                    del stack[idx]
                    break


def _safe_cut_boundaries(remaining: str, cut: int) -> int:
    """Корректирует границу разреза так, чтобы не разрывать `<...>` и `&...;`."""
    if cut >= len(remaining):
        return len(remaining)
    piece = remaining[:cut]
    lt = piece.rfind("<")
    gt = piece.rfind(">")
    if lt > gt:
        if lt > 0:
            cut = lt
        else:
            close_gt = remaining.find(">", lt)
            if close_gt != -1:
                cut = close_gt + 1
    piece = remaining[:cut]
    amp = piece.rfind("&")
    if amp != -1 and ";" not in piece[amp:]:
        if amp > 0:
            cut = amp
        else:
            semi = remaining.find(";", amp)
            if semi != -1 and semi - amp <= 16:
                cut = semi + 1
    return max(1, cut)


def split_html_safe(text: str, limit: int = 3600) -> list[str]:
    """Tag-balanced сплит экранированного HTML на куски ≤ limit без разрыва тегов и `&...;`."""
    body = clean_text(text)
    if len(body) <= limit:
        return [body]

    chunks: list[str] = []
    remaining = body
    open_stack: list[tuple[str, str]] = []

    while remaining:
        prefix = "".join(f"<{tag}{attrs}>" for tag, attrs in open_stack)
        if len(prefix) + len(remaining) <= limit:
            chunks.append(prefix + remaining)
            break

        base_closing_len = sum(len(f"</{tag}>") for tag, _attrs in open_stack)
        avail = max(1, limit - len(prefix) - base_closing_len)

        cut = remaining.rfind("\n", 0, avail)
        if cut < avail // 2:
            cut = remaining.rfind(" ", 0, avail)
        if cut <= 0:
            cut = avail
        cut = _safe_cut_boundaries(remaining, cut)

        piece = remaining[:cut]
        chunk_stack = list(open_stack)
        _update_tag_stack(piece, chunk_stack)
        closing = "".join(f"</{tag}>" for tag, _attrs in reversed(chunk_stack))
        candidate = prefix + piece.rstrip() + closing

        while len(candidate) > limit and cut > 1 and limit > len(prefix) + base_closing_len:
            overflow = len(candidate) - limit
            target_cut = cut - overflow
            if target_cut < 1:
                break
            new_cut = remaining.rfind("\n", 0, target_cut + 1)
            if new_cut < target_cut // 2:
                new_cut = remaining.rfind(" ", 0, target_cut + 1)
            if new_cut <= 0:
                new_cut = target_cut
            new_cut = _safe_cut_boundaries(remaining, new_cut)
            if new_cut >= cut:
                new_cut = _safe_cut_boundaries(remaining, target_cut)
                if new_cut >= cut:
                    break
            cut = new_cut
            piece = remaining[:cut]
            chunk_stack = list(open_stack)
            _update_tag_stack(piece, chunk_stack)
            closing = "".join(f"</{tag}>" for tag, _attrs in reversed(chunk_stack))
            candidate = prefix + piece.rstrip() + closing

        chunks.append(candidate)
        open_stack = chunk_stack
        remaining = remaining[cut:].lstrip("\n ")

    return chunks or [""]


def fmt_size(size: Any) -> str:
    """Размер файла по-человечески: `1.2 МБ` / `512 КБ`."""
    try:
        value = int(size or 0)
    except (TypeError, ValueError):
        value = 0
    if value <= 0:
        return "—"
    if value < 1024:
        return f"{value} Б"
    if value < 1024 * 1024:
        return f"{max(1, round(value / 1024))} КБ"
    return f"{value / (1024 * 1024):.1f} МБ"


def fmt_date(value: Any, *, with_time: bool = False) -> str:
    """`2026-12-16T12:34:56+00:00` → `2026-12-16` (или с `HH:MM`)."""
    text = clean_text(value).strip()
    if not text:
        return ""
    if "T" in text:
        date_part, time_part = text.split("T", 1)
        return f"{date_part} {time_part[:5]}" if with_time else date_part
    return text[:16] if with_time else text[:10]


async def safe_edit(
    callback: types.CallbackQuery,
    text: str,
    reply_markup: InlineKeyboardMarkup | None = None,
) -> None:
    """Редактирует сообщение карточки, игнорируя `message is not modified` (с plain-text fallback)."""
    message = getattr(callback, "message", None)
    if message is None:
        return
    body = clip(text, MAX_MESSAGE_CHARS)
    try:
        await message.edit_text(
            body,
            parse_mode="HTML",
            reply_markup=reply_markup,
            disable_web_page_preview=True,
        )
        return
    except TelegramBadRequest as exc:
        msg_lower = str(exc).lower()
        if "message is not modified" in msg_lower:
            return
        if "can't parse entities" in msg_lower or "parse" in msg_lower:
            try:
                await message.edit_text(
                    clip(strip_html_tags(body), MAX_MESSAGE_CHARS),
                    reply_markup=reply_markup,
                    disable_web_page_preview=True,
                )
                return
            except Exception:  # noqa: BLE001
                pass
        try:
            await message.answer(
                body,
                parse_mode="HTML",
                reply_markup=reply_markup,
                disable_web_page_preview=True,
            )
        except TelegramBadRequest:
            try:
                await message.answer(
                    clip(strip_html_tags(body), MAX_MESSAGE_CHARS),
                    reply_markup=reply_markup,
                    disable_web_page_preview=True,
                )
            except Exception:  # noqa: BLE001
                logger.info("Не удалось обновить сообщение: %s", exc)
        except Exception:  # noqa: BLE001
            logger.info("Не удалось обновить сообщение: %s", exc)
    except Exception as exc:  # noqa: BLE001
        logger.info("Не удалось обновить сообщение: %s", exc)


async def send_html(
    message: types.Message,
    text: str,
    reply_markup: InlineKeyboardMarkup | None = None,
) -> None:
    """Отправляет HTML-сообщение; при отказе Telegram повторяет как plain text."""
    body = clip(text, MAX_MESSAGE_CHARS)
    try:
        await message.answer(
            body,
            parse_mode="HTML",
            reply_markup=reply_markup,
            disable_web_page_preview=True,
        )
    except TelegramBadRequest as exc:
        logger.warning("HTML-сообщение отклонено Telegram (%s) — шлём как текст", exc)
        plain = clip(strip_html_tags(body), MAX_MESSAGE_CHARS)
        await message.answer(plain, reply_markup=reply_markup, disable_web_page_preview=True)


async def send_text(
    message: types.Message,
    text: str,
    reply_markup: InlineKeyboardMarkup | None = None,
) -> None:
    """Обычный текст (без HTML)."""
    await message.answer(clip(text, MAX_MESSAGE_CHARS), reply_markup=reply_markup)


__all__ = [
    "MAX_MESSAGE_CHARS",
    "MAX_TELEGRAM_TEXT",
    "clean_text",
    "clip",
    "clip_field",
    "esc",
    "fmt_date",
    "fmt_size",
    "latex_to_unicode",
    "md_to_tg_html",
    "safe_edit",
    "sanitize_display_text",
    "send_html",
    "send_text",
    "split_html_safe",
    "strip_html_tags",
]
