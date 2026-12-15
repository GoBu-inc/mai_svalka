"""3-ступенчатый авто-нейминг учебных материалов (Фаза 7D-1).

Задача — навсегда убрать безликие «Учебный материал», «Учебный материал 1»,
`scan_04.pdf` и `file (1)` из публичных полей `materials.title`/`description`.

Ступени:
1. **Без LLM** — заголовок и описание из уже обезличенного `content_text`
   (первые ~2 000 символов, без титульника/шума/кода).
2. **Бесплатный GigaChat** — JSON `{title, description}` по фрагменту, который
   УЖЕ прошёл `privacy.py`; модель получает предмет и тип материала.
3. **Двойная защита и фолбэк** — сгенерированные поля повторно прогоняются через
   `privacy.py` (никаких ФИО/шифров групп/email/телефонов), а для сканов и при
   недоступности GigaChat собирается информативное название из метаданных:
   `Лабораторная работа · Информатика (PDF)`.

Модуль лёгкий: ни torch, ни sentence_transformers, ни БД. Проверяется отдельным
процессом (`python -m tests.test_material_naming`), как `tests.test_privacy`.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Callable

from . import privacy
from .vision import is_noisy_ocr

#: Сколько символов текста смотрим (ступень 1) и отправляем в GigaChat (ступень 2).
TEXT_WINDOW = 2000
#: Минимум полезного текста для LLM: короче — сразу фолбэк.
MIN_USEFUL_CHARS = 150
TITLE_MAX = 110
DESCRIPTION_MAX = 280

#: Фаза 19: нейминг — через DeepSeek (фон, под дневным стоп-краном). GigaChat отключён.
LLM_PROVIDERS = ("deepseek",)

#: Названия, которые считаются безликими (нормализуются перед проверкой).
_GENERIC_TITLE_RE = re.compile(
    r"^(?:"
    r"учебн\w*\s+материал\w*"
    r"|материал\w*"
    r"|без\s+названия"
    r"|untitled|document|documento|doc|file|new\s+document"
    r"|img|image|photo|picture|scan|dsc"
    r")\s*(?:[№#\-_. ]*\d{1,3})?$",
    re.IGNORECASE,
)
#: Технические имена файлов: `scan_04`, `img_12`, `lab1_v2`, `file (1)`, `doc-3`.
_TECH_NAME_RE = re.compile(
    r"^(?:"
    r"(?:scan|img|image|dsc|photo|picture|doc|document|file|lab|lr|pr|variant|v)"
    r"[\s_\-.]*(?:\d{1,3}|[а-яa-z])?"
    r"(?:[\s_\-.]+(?:v|ver|version|final|copy|копия|итог)?\d{0,3})?"
    r")\s*(?:\(\d{1,2}\))?$",
    re.IGNORECASE,
)
#: Строки титульника/служебного шума — из них заголовок не берём.
_NOISE_MARKERS = (
    "московский авиационный институт",
    "национальный исследовательский университет",
    "институт №",
    "факультет",
    "кафедра",
    "автоматически собрано",
    "открытый студенческий архив",
    "проверил",
    "выполнил",
    "студент",
    "оглавление",
    "содержание",
    "министерство",
    "федеральное государственное",
)
#: Символы кода/консоли: такие строки заголовком быть не могут.
_CODE_MARKERS = ("$", ">", "{", "}", ";", "~/", "console", "@", "::", "()", "gcc", "makefile")

#: Явные шаблоны заголовков методичек/лабораторных/билетов (ступень 1).
_TITLE_PATTERNS = tuple(
    re.compile(pattern, re.IGNORECASE)
    for pattern in (
        r"^лабораторн\w+\s+работа(?:\s*(?:№|номер)?\s*\d+)?(?:\s+по\s+курсу\s+.+)?",
        r"^лабораторн\w+\s+практикум.*",
        r"^конспект\s+лекций.*",
        r"^лекци\w+.*",
        r"^методическ\w+\s+указани\w+.*",
        r"^учебн\w+\s+пособие.*",
        r"^курсов\w+\s+работ\w*.*",
        r"^реферат.*",
        r"^отч[её]т.*",
        r"^контрольн\w+\s+работ\w*.*",
        r"^экзаменационн\w+\s+билет\w*.*",
        r"^практикум.*",
        r"^домашн\w+\s+задани\w+.*",
        r"^типов\w+\s+расч[её]т.*",
        r"^задачи?\s+и\s+упражнени\w+.*",
        r"^вопросы\s+к\s+(?:экзамену|зач[её]ту).*",
    )
)

#: Человеческие подписи типов (совпадают по смыслу с frontend `MATERIAL_TYPE_META`).
TYPE_LABELS = {
    "lecture": "Лекции",
    "lab": "Лабораторная работа",
    "homework": "Домашнее задание",
    "coursework": "Курсовая работа",
    "exam": "Экзаменационные билеты",
    "test": "Контрольная работа",
    "report": "Отчёт",
    "other": "Учебные материалы",
}

_SYSTEM_PROMPT = (
    "Ты — библиотекарь учебных материалов Московского авиационного института. "
    "По фрагменту ОБЕЗЛИЧЕННОГО текста файла придумай название и краткое описание. "
    "Требования:\n"
    "1. Только русский язык, без англицизмов и воды.\n"
    "2. Никаких ФИО (студентов и преподавателей), номеров и шифров групп, email, "
    "телефонов, ссылок, названий вуза — их в ответе быть не должно.\n"
    "3. Не выдумывай факты: только то, что реально видно в тексте.\n"
    "4. title — 4–10 слов, до 110 символов, отражает реальную тему файла "
    "(например: «Конспект лекций: линейные ДУ и уравнения с постоянными коэффициентами»).\n"
    "5. description — 1–2 коротких предложения о содержании: темы, формулы, "
    "примеры, наличие билетов или задач, до 280 символов.\n"
    'Ответ — строго JSON-объект: {"title": "...", "description": "..."}'
)


@dataclass(slots=True)
class MaterialNames:
    """Результат нейминга: что подставить и откуда взялось (`source`)."""

    title: str | None
    description: str | None
    source: str  # text | llm | fallback | none



def _normalize_title(value: str | None) -> str:
    """Убирает расширение, подчёркивания и лишние пробелы из названия/имени файла."""
    text = str(value or "").strip()
    text = re.sub(
        r"\.(?:pdf|docx?|pptx?|txt|md|zip|rar|7z|djvu|rtf|odt|xlsx?|csv"
        r"|png|jpe?g|gif|bmp|webp|tiff?)$",
        "",
        text,
        flags=re.I,
    )
    text = re.sub(r"[_]+", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def is_generic_title(title: str | None) -> bool:
    """Безликое/техническое название: «Учебный материал 1», `scan_04.pdf`, `file (1)`."""
    # Фаза 13: фото-материал с маркером `[Фото, N стр.]` уже назван человеком
    # (или детерминированным фолбэком) — worker не должен его переименовывать.
    if re.search(r"\[(?:Фото|Скан)\b", str(title or ""), re.IGNORECASE):
        return False
    text = _normalize_title(title)
    if not text:
        return True
    if len(text) < 4:
        return True
    lowered = text.lower()
    if _GENERIC_TITLE_RE.match(lowered) or _TECH_NAME_RE.match(lowered):
        return True
    # Только цифры/пунктуация — мусор («004», «12.03»).
    if re.fullmatch(r"[\d\s.,\-_№#()]+", text):
        return True
    # Голое имя файла без темы: `lab1 v2`, `file (1)`.
    if re.fullmatch(r"(?:файл|file|lab|scan|img)[\s_\-]*\(?\d+\)?(?:[\s_\-]+v\d+)?", lowered):
        return True
    return False


def _is_service_description(value: str | None) -> bool:
    """Служебное описание (`Автоматически собрано: https://…`) — не содержательное."""
    low = re.sub(r"\s+", " ", str(value or "")).strip().lower()
    if not low:
        return True
    if low.startswith(("автоматически собрано", "открытый студенческий архив")):
        return True
    return bool(re.fullmatch(r"(?:https?://|www\.)\S+", low))


def is_service_description(value: str | None) -> bool:
    """Публичная обёртка: служебное описание (`Автоматически собрано: URL`)."""
    return _is_service_description(value)


#: Слова-должности в начале строки: «доцент 806 кафедры» — титульник, а не тема.
_POSITION_START_RE = re.compile(
    r"^(?:доцент|профессор|ассистент|заведующий|студент(?:ка)?|преподаватель"
    r"|кафедра|кафедры|факультет|институт|университет)\b",
    re.IGNORECASE,
)


def is_noise_title(value: str | None) -> bool:
    """«доцент 806 кафедры», «Only natural numbers are allowed!» — не тема материала.

    Такие названия приходят от GigaChat, когда начало текста — титульник или
    консольный вывод. Легитимные темы с словом «кафедры» внутри
    («Типовой лабораторный журнал кафедры физики») не трогаем.
    """
    text = re.sub(r"\s+", " ", str(value or "")).strip()
    if not text:
        return True
    letters = re.findall(r"[A-Za-zА-Яа-яЁё]", text)
    if letters:
        latin = sum(1 for char in letters if char.isascii())
        if latin / len(letters) > 0.6 and len(text) > 12:
            return True
    if _POSITION_START_RE.match(text):
        return True
    # «преподаватель 806», «доцент кафедры 806» — должность без темы.
    if re.match(r"^(?:доцент|профессор|ассистент|старший преподаватель)\b", text, re.IGNORECASE):
        return True
    # Титульник-обрывок: мало слов и упоминание кафедры без предметной темы.
    if len(text.split()) <= 4 and re.search(r"\bкафедр\w*\b", text, re.IGNORECASE):
        return True
    return False


def is_noisy_title(value: str | None) -> bool:
    """Заголовок — OCR-кракозябры («ПЕ ми 3 tere т)»), а не тема материала.

    Фаза 20: плохой скан давал 600+ символов OCR-мусора, обходил порог Vision и
    получал мусорный заголовок. Такой заголовок нельзя сохранять локальным
    text-неймингом — его должен заменить DeepSeek или аккуратный фолбэк.
    """
    text = str(value or "").strip()
    if not text:
        return False
    if re.search(r"\[(?:Фото|Скан)\b", text, re.IGNORECASE):
        return False  # детерминированный маркер фото-материала — не мусор
    return is_noisy_ocr(text)


def is_garbage_description(value: str | None) -> bool:
    """Описание-OCR-мусор: КАПС-полотно или слово, повторённое 3+ раза.

    GigaChat иногда возвращает описанием распознанный титульник скана
    («ФЕДОТЕНКОВ ОБОБЩЕННЫЕ ФУНКЦИИ… ФЕДОТЕНКОВ …»). Такое описание хуже
    честного фолбэка из метаданных.
    """
    text = re.sub(r"\s+", " ", str(value or "")).strip()
    if len(text) < 40:
        return False
    letters = [char for char in text if char.isalpha()]
    if letters:
        upper = sum(1 for char in letters if char.isupper())
        if upper / len(letters) > 0.65:
            return True
    counts: dict[str, int] = {}
    for word in re.findall(r"[А-Яа-яЁёA-Za-z]{4,}", text.lower()):
        counts[word] = counts.get(word, 0) + 1
    return bool(counts) and max(counts.values()) >= 3


def needs_naming(title: str | None, description: str | None) -> bool:
    """Нужно ли догенерировать поля: generic/шумный title, пустое/служебное/мусорное описание."""
    return (
        is_generic_title(title)
        or is_noise_title(title)
        or is_noisy_title(title)
        or _is_service_description(description)
        or is_garbage_description(description)
    )


def _clean_lines(content_text: str | None, limit: int = TEXT_WINDOW) -> list[str]:
    """Строки первого окна текста без титульника, разметки и консольного мусора."""
    raw = str(content_text or "")[: limit * 2]
    result: list[str] = []
    for line in raw.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        text = line.strip().lstrip("#*>-•·").strip()
        text = re.sub(r"\s+", " ", text)
        if not text or len(text) < 3:
            continue
        # «Учебный материал 1 Отчёт по…» → «Отчёт по…» (префикс-заглушка снята).
        stripped = re.sub(
            r"^(?:учебн\w*\s+материал\w*|материал\w*)\s*(?:[№#\-_. ]*\d{1,3})?\s*[:.\-–—]?\s*",
            "",
            text,
            flags=re.IGNORECASE,
        ).strip()
        if stripped and len(stripped.split()) >= 2:
            text = stripped
        if is_generic_title(text):
            continue
        lowered = text.lower()
        if any(marker in lowered for marker in _NOISE_MARKERS):
            continue
        if any(marker in text for marker in _CODE_MARKERS):
            continue
        # OCR-кракозябры («ПЕ ми 3 tere т)`) не годятся ни в заголовок, ни в описание.
        if is_noisy_title(text):
            continue
        # Строка должна содержать хотя бы два слова с буквами.
        words = [
            word for word in re.split(r"\s+", text) if re.search(r"[А-Яа-яЁёA-Za-z]{2,}", word)
        ]
        if len(words) < 2:
            continue
        result.append(text)
        if sum(len(item) for item in result) >= limit:
            break
    return result


def _trim_title(value: str) -> str:
    """Обрезает название до 110 символов по границе слова, без «хвостовой» пунктуации."""
    text = re.sub(r"\s+", " ", value).strip(" .,:;-–—«»\"'")
    if len(text) <= TITLE_MAX:
        return text
    cut = text[:TITLE_MAX]
    if " " in cut:
        cut = cut[: cut.rfind(" ")]
    return cut.rstrip(" .,:;-–—")


_URL_RE = re.compile(r"(?:https?://|www\.)\S+", re.IGNORECASE)
_EMAIL_RE = re.compile(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}")
_PHONE_RE = re.compile(r"(?<!\d)(?:\+7|8)[\s\-().]*\d{3}[\s\-().]*\d{3}[\s\-]*\d{2}[\s\-]*\d{2}(?!\d)")
_CONTACT_RE = re.compile(r"(?:https?://)?(?:t\.me|vk\.com|github\.com)/\S+", re.IGNORECASE)


_GENERIC_DISCIPLINES = {"другое", "общее", "прочее", "new subject", "new_subject", "none", "null"}


def _metadata_text(value: str, limit: int = 80) -> str:
    """Метаданные из БД (предмет) — только контакты и ссылки вырезаем.

    `privacy.sanitize_text` здесь не годится: он трактует строку «Информатика»
    как фамилию и превращает её в `[скрыто]`, а название предмета — доверенное
    поле справочника, не пользовательский текст.
    """
    text = _URL_RE.sub(" ", str(value or ""))
    text = _CONTACT_RE.sub(" ", text)
    text = _EMAIL_RE.sub(" ", text)
    text = _PHONE_RE.sub(" ", text)
    text = re.sub(r"\s+", " ", text).strip(" .,:;-–—")[:limit]
    if text.lower() in _GENERIC_DISCIPLINES:
        return ""
    return text


def _finalize_title(value: str) -> str:
    """Титул/LLM-ответ → публичный заголовок: `privacy.py`, без `[скрыто]`, ≤110."""
    text = privacy.sanitize_title(str(value or ""))
    text = text.replace(privacy.REDACTED, " ")
    return _trim_title(re.sub(r"\s+", " ", text))


def title_from_text(content_text: str | None) -> str | None:
    """Ступень 1: осмысленный заголовок из очищенного текста (без LLM)."""
    lines = _clean_lines(content_text)
    if not lines:
        return None

    for line in lines[:15]:
        for pattern in _TITLE_PATTERNS:
            match = pattern.match(line)
            if match:
                candidate = _finalize_title(match.group(0))
                if (
                    not is_generic_title(candidate)
                    and not is_noise_title(candidate)
                    and not is_noisy_title(candidate)
                    and len(candidate) >= 8
                ):
                    return candidate

    # Запасной вариант: первая содержательная строка 3–14 слов без чисел-мусора.
    for line in lines[:8]:
        if re.search(r"\d{4,}", line) or re.search(r"(?:рис|табл|формул|стр)\b", line, re.I):
            continue
        words = line.split()
        if 3 <= len(words) <= 14 and line[:1].isupper():
            candidate = _finalize_title(line)
            if (
                not is_generic_title(candidate)
                and not is_noise_title(candidate)
                and not is_noisy_title(candidate)
                and len(candidate) >= 12
            ):
                return candidate
    return None


def _strip_markdown(value: str) -> str:
    """Убирает сырую Markdown-разметку из описания (`#`, `* :`, `>`, бэктики).

    M-3: GigaChat/OCR возвращали описания вида «# Тема 3 * : ...» — в карточке
    это выглядело как мусор.
    """
    text = str(value or "")
    text = re.sub(r"^\s*[#>]+\s*", "", text, flags=re.MULTILINE)
    text = re.sub(r"[*_`]+", " ", text)
    text = re.sub(r"\s*:\s*", ": ", text)
    return re.sub(r"\s+", " ", text).strip()


def _cut_at_sentence(value: str, limit: int) -> str:
    """Обрезает строго по границе предложения (или слова), а не на середине (M-3)."""
    text = re.sub(r"\s+", " ", str(value or "")).strip()
    if len(text) <= limit:
        return text
    window = text[:limit]
    boundary = max(window.rfind("."), window.rfind("!"), window.rfind("?"))
    if boundary >= 40:
        return window[: boundary + 1].strip()
    if " " in window:
        window = window[: window.rfind(" ")]
    return window.rstrip(" ,;:—-")


def sanitize_description(text: str | None) -> str:
    """Описание через `privacy.py` + зачистка разметки/обрезка по предложению (M-3)."""
    value = privacy.sanitize_text(str(text or ""))
    value = _strip_markdown(value)
    # «…транзакции 3» — висящий номер раздела в конце: не обрываем фразу цифрой.
    value = re.sub(r"\s+\d{1,2}$", "", value)
    value = re.sub(r"\s+", " ", value).strip(" .,:;-–—")
    if not value or privacy.residual_pii(value):
        return ""
    value = _cut_at_sentence(value, DESCRIPTION_MAX)
    return value.rstrip(" ,.;:—-")


def description_from_text(content_text: str | None, title: str | None = None) -> str | None:
    """1–2 содержательных предложения из начала текста (если текста достаточно)."""
    raw = re.sub(r"\s+", " ", str(content_text or "")[:TEXT_WINDOW]).strip()
    if len(raw) < MIN_USEFUL_CHARS:
        return None
    normalized_title = re.sub(r"\s+", " ", str(title or "")).strip().lower()
    picked: list[str] = []
    for sentence in re.split(r"(?<=[.!?])\s+", raw):
        value = sentence.strip(" #*->•·").strip()
        if not 30 <= len(value) <= 220:
            continue
        lowered = value.lower()
        if any(
            marker in lowered
            for marker in (
                "учебный материал",
                "московский авиационный",
                "автоматически собрано",
                "оглавление",
                "[скрыто]",
            )
        ):
            continue
        if normalized_title and lowered.startswith(normalized_title[:40]):
            continue
        if is_noisy_title(value):
            continue
        cleaned = sanitize_description(value)
        # REDACTED/ПДн внутри фразы — не рискуем: описание возьмём из метаданных.
        if not cleaned or privacy.REDACTED in cleaned:
            continue
        picked.append(cleaned)
        if len(" ".join(picked)) >= 140:
            break
    if not picked:
        return None
    return sanitize_description(" ".join(picked))[:DESCRIPTION_MAX].rstrip(" ,.;:—-") or None


def _extension(filename: str | None) -> str:
    match = re.search(r"\.([A-Za-z0-9]{2,5})$", str(filename or "").strip())
    return match.group(1).upper() if match else ""


def fallback_title(
    *,
    discipline: str = "",
    material_type: str = "other",
    filename: str = "",
    course: int | None = None,
    material_id: int | None = None,
) -> str:
    """Ступень 3: информативное название из метаданных (скан, LLM недоступен).

    Пример: `Лабораторная работа · Информатика (PDF)`; если предмета нет —
    добавляется короткий номер, чтобы названия не слипались.
    """
    label = TYPE_LABELS.get(str(material_type or "other").lower(), TYPE_LABELS["other"])
    subject = _metadata_text(discipline, 80)
    if is_generic_title(subject):
        subject = ""

    extras: list[str] = []
    extension = _extension(filename)
    if extension and extension != "MD":
        # M-3: формат `MD` не дописываем в название — он и так в карточке файла.
        extras.append(extension)
    if course and 1 <= int(course) <= 6:
        extras.append(f"{course} курс")
    if material_id and not subject:
        extras.append(f"№{material_id}")

    base = f"{label} · {subject}" if subject else label
    title = f"{base} ({', '.join(extras)})" if extras else base
    return _trim_title(title) or label


def fallback_description(
    *,
    discipline: str = "",
    material_type: str = "other",
    filename: str = "",
    course: int | None = None,
) -> str:
    """Короткое честное описание из метаданных (когда текста нет или LLM упал)."""
    label = TYPE_LABELS.get(str(material_type or "other").lower(), TYPE_LABELS["other"]).lower()
    subject = _metadata_text(discipline, 80)

    if subject and not is_generic_title(subject):
        head = f"Материал по предмету «{subject}»"
    else:
        head = "Учебный материал"
    detail = f"Тип: {label}"
    if course and 1 <= int(course) <= 6:
        detail += f", {course} курс"
    extension = _extension(filename)
    if extension:
        detail += f", формат {extension}"
    return f"{head}. {detail}."[:DESCRIPTION_MAX]



def parse_llm_json(raw: str | None) -> dict | None:
    """Достаёт JSON-объект из ответа модели (в т.ч. в ```json-обёртке)."""
    text = str(raw or "").replace("```json", "```").replace("```", "").strip()
    if not text:
        return None
    start = text.find("{")
    end = text.rfind("}")
    if start < 0 or end <= start:
        return None
    try:
        data = json.loads(text[start : end + 1])
    except json.JSONDecodeError:
        return None
    return data if isinstance(data, dict) else None


def _default_llm_call(messages: list[dict[str, str]]) -> str:
    """DeepSeek-вызов (фон): импорт ленивый, чтобы модуль оставался лёгким."""
    from ..llm_client import chat_sync

    return chat_sync(messages, temperature=0.2, json_mode=True, providers=list(LLM_PROVIDERS))


def _llm_names(
    *,
    window: str,
    discipline: str,
    material_type: str,
    llm_call: Callable[[list[dict[str, str]]], str],
) -> tuple[str, str]:
    """Ступень 2: JSON `{title, description}` от GigaChat. Ошибки → ("", "")."""
    label = TYPE_LABELS.get(str(material_type or "other").lower(), TYPE_LABELS["other"])
    user_prompt = (
        f"Предмет: {discipline or 'не указан'}\n"
        f"Тип материала: {label}\n"
        f"Фрагмент текста:\n{window}\n\n"
        "Верни JSON с полями title и description."
    )
    messages = [
        {"role": "system", "content": _SYSTEM_PROMPT},
        {"role": "user", "content": user_prompt},
    ]
    try:
        raw = llm_call(messages)
    except Exception:  # noqa: BLE001 — недоступность LLM не должна ломать индексацию
        return "", ""
    data = parse_llm_json(raw)
    if not data:
        return "", ""
    title = _finalize_title(str(data.get("title") or ""))
    description = sanitize_description(str(data.get("description") or ""))
    if (
        is_generic_title(title)
        or len(title) < 8
        or is_noise_title(title)
        or is_noisy_title(title)
    ):
        title = ""
    if description and (
        privacy.REDACTED in description
        or len(description) < 25
        or is_garbage_description(description)
    ):
        description = ""
    return title, description


def suggest_names(
    *,
    content_text: str | None,
    discipline: str = "",
    material_type: str = "other",
    filename: str = "",
    course: int | None = None,
    material_id: int | None = None,
    use_llm: bool = True,
    llm_call: Callable[[list[dict[str, str]]], str] | None = None,
    min_useful_chars: int = MIN_USEFUL_CHARS,
) -> MaterialNames:
    """Полный 3-ступенчатый нейминг. Возвращает непустые title и description.

    `llm_call` инъектируется в тестах; в проде — `chat_sync(providers=["gigachat"])`.
    """
    lines = _clean_lines(content_text)
    useful_chars = sum(len(item) for item in lines)
    title = title_from_text(content_text)
    if title and (is_generic_title(title) or is_noisy_title(title)):
        # OCR-мусор («ПЕ ми 3 tere т)») локальным неймингом не сохраняем:
        # уступаем DeepSeek (если есть полезный текст) или фолбэку.
        title = None
    description = (
        description_from_text(content_text, title) if useful_chars >= min_useful_chars else None
    )
    source = "text" if title else "none"

    if use_llm and useful_chars >= min_useful_chars and (not title or not description):
        window = "\n".join(lines)[:TEXT_WINDOW]
        llm_title, llm_description = _llm_names(
            window=window,
            discipline=discipline,
            material_type=material_type,
            llm_call=llm_call or _default_llm_call,
        )
        if llm_title:
            title = llm_title
            source = "llm"
        if llm_description:
            description = llm_description
            if source == "none":
                source = "llm"

    if not title or is_generic_title(title) or is_noisy_title(title):
        title = fallback_title(
            discipline=discipline,
            material_type=material_type,
            filename=filename,
            course=course,
            material_id=material_id,
        )
        source = "fallback"

    if not description:
        description = fallback_description(
            discipline=discipline,
            material_type=material_type,
            filename=filename,
            course=course,
        )
        if source == "none":
            source = "fallback"

    return MaterialNames(title=title, description=description, source=source)


__all__ = [
    "DESCRIPTION_MAX",
    "MIN_USEFUL_CHARS",
    "MaterialNames",
    "TEXT_WINDOW",
    "TITLE_MAX",
    "TYPE_LABELS",
    "description_from_text",
    "fallback_description",
    "fallback_title",
    "is_garbage_description",
    "is_generic_title",
    "is_noise_title",
    "is_noisy_title",
    "is_service_description",
    "needs_naming",
    "parse_llm_json",
    "sanitize_description",
    "suggest_names",
    "title_from_text",
]

