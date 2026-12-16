"""Обезличивание студенческих учебных материалов МАИ (Фаза 6).

Жёсткое разделение источников:

* **Официальные** (`mai.ru`, `files.mai.ru`, `institutes.mai.ru`, `mai904.ru`,
  `strela.mai.ru`) — авторы-преподаватели и официальные ссылки сохраняются;
* **Студенческие** (`github_mai` и открытые архивы) — включается строгий режим:
  ни ФИО/инициалов студента, ни контактов, ни ников, ни ссылок на личные
  репозитории/профили не должно попасть ни в публичные поля материала, ни в файл,
  ни в чанки RAG.

Модуль намеренно лёгкий: только стандартная библиотека + `pypdf` (он уже есть в
образе `scraper`). Никаких `torch`/`transformers` — см. `tests/test_no_ml_imports.py`.
"""
from __future__ import annotations

import io
import re
import zipfile
from typing import Any
from xml.etree import ElementTree as ET

REDACTED = "[скрыто]"

#: Признаки mojibake: UTF-8 байты кириллицы, прочитанные как cp1251 (`╨┤╨╗╤П`).
_MOJIBAKE_MARKERS = ("╨", "╤", "╬", "╧", "╪", "╫")


def _decode_mojibake_token(token: str) -> str | None:
    for encoding in ("cp866", "cp1251", "cp437"):
        try:
            return token.encode(encoding).decode("utf-8")
        except (UnicodeEncodeError, UnicodeDecodeError):
            continue
    return None


def fix_mojibake(text: str | None) -> str:
    """Восстанавливает кириллицу из cp866/cp1251/cp437-mojibake (`╨Т╨╗╨░╨┤` → `Влад`).

    GitHub-файлы иногда закоммичены с именами в cp866/cp1251: путь приходит как
    последовательность `╨…`, из-за чего ФИО студента не распознавалось
    санитайзером и попадало в заголовок.
    """
    value = str(text or "")
    if not value or not any(marker in value for marker in _MOJIBAKE_MARKERS):
        return value
    best = value
    best_cyr = len(re.findall(r"[А-Яа-яЁё]", value))
    for encoding in ("cp866", "cp1251", "cp437"):
        try:
            repaired = value.encode(encoding).decode("utf-8")
        except (UnicodeEncodeError, UnicodeDecodeError):
            continue
        cyr = len(re.findall(r"[А-Яа-яЁё]", repaired))
        if cyr > best_cyr:
            best, best_cyr = repaired, cyr
    if best_cyr > len(re.findall(r"[А-Яа-яЁё]", value)):
        return best
    # Смешанный текст (символы вне cp866): чиним по токенам, разделители сохраняем.
    parts = re.split(r"(\s+)", value)
    for index, part in enumerate(parts):
        if not part or part.isspace() or not any(m in part for m in _MOJIBAKE_MARKERS):
            continue
        repaired = _decode_mojibake_token(part)
        if repaired:
            parts[index] = repaired
    return "".join(parts)

#: Нейтральное публичное описание материала из студенческого источника.
NEUTRAL_STUDENT_DESCRIPTION = "Открытый студенческий архив МАИ"

#: Минимум полезного текста после очистки: сканы без текстового слоя и пустышки
#: в библиотеку не попадают (лог `skipped_empty_or_scan_pdf`).
MIN_USEFUL_TEXT_CHARS = 300

#: Флаг источника: включать строгую анонимизацию.
ANONYMIZE_FLAG = "anonymize_student_content"

# --- Шифры учебных групп: «М8О-211Б-23», «М3О 304Б 22» → номер института ---------

# Слева допускаем `_`, `/`, `-` (имена файлов вида `ЛР3_М8О-211Б-23.pdf`), но не буквы/цифры.
_GROUP_RE = re.compile(
    r"(?<![А-Яа-яЁёA-Za-z0-9])[МM]\s*(\d{1,2})\s*[ОOо0](?![\d])"
)
# Год в конце НЕ обязателен: «М8О-307Б», «М8О-407Б», «Т3О-205» — тоже шифры групп
# (аудит 11.12.2026, P0-1: такие коды проходили в RAG и попадали в ответы ИИ).
_GROUP_FULL_RE = re.compile(
    r"(?<![0-9A-Za-zА-Яа-яЁё])[МMТT]\s*\d{1,2}\s*[ОOо0](?![\d])\s*"
    r"(?:[-–—]?\s*\d{2,3}\s*[А-ЯЁA-Zа-яё]?)?"
    r"(?:[-–—]?\s*\d{2}(?![\d]))?"
)
#: Префикс строки: маркеры комментариев кода и нумерация (`2 * `, `//`, `#`, `/*`, `12.`).
_LINE_PREFIX = r"^[ \t]*(?:(?:/{2,}|\*|/\*+|#|\d{1,3}\s*[.)*])\s*)*"


def extract_institute_number(*values: str | None) -> int | None:
    """Номер института МАИ из шифра группы (`М3О` → 3, `М8О` → 8)."""
    for value in values:
        if not value:
            continue
        for match in _GROUP_RE.finditer(str(value)):
            number = int(match.group(1))
            if 1 <= number <= 12:
                return number
    return None


#: Код кафедры в тексте: «Кафедра 402», «каф. 610», «кафедры № 902».
_DEPARTMENT_RE = re.compile(r"(?:кафедр[аы]|каф\.)\s*№?\s*(\d{3,4})", re.IGNORECASE)


def institute_from_department(text: str | None) -> int | None:
    """Номер института по коду кафедры из текста (`402` → 4, `1101` → 11).

    Нужен для студенческих конспектов без шифра группы: на титульнике часто
    написано «Кафедра 402», и материал можно привязать к дереву знаний.
    """
    match = _DEPARTMENT_RE.search(str(text or ""))
    if not match:
        return None
    code = match.group(1)
    number = int(code[:1]) if len(code) == 3 else int(code[:2])
    return number if 1 <= number <= 12 else None



# --- Шаблоны персональных данных ------------------------------------------------

_EMAIL_RE = re.compile(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}")
_PHONE_RE = re.compile(
    r"(?<!\d)(?:\+7|8)[\s\-().]*\d{3}[\s\-().]*\d{3}[\s\-]*\d{2}[\s\-]*\d{2}(?!\d)"
)
_TELEGRAM_RE = re.compile(
    r"(?:https?://)?(?:www\.)?(?:t\.me|telegram\.me)/[A-Za-z0-9_+\-]+", re.IGNORECASE
)
_NICK_RE = re.compile(r"(?<![\w@])@[A-Za-z0-9_]{4,32}\b")
_SOCIAL_RE = re.compile(
    r"(?:https?://)?(?:www\.|m\.)?(?:vk\.com|vk\.ru|ok\.ru|instagram\.com|youtube\.com/"
    r"(@|channel/|user/)|youtu\.be|tiktok\.com|facebook\.com)/[^\s)\]\"'<>]*",
    re.IGNORECASE,
)
_GIT_RE = re.compile(
    r"(?:https?://)?(?:www\.)?(?:github\.com|gitlab\.com|bitbucket\.org)"
    r"/[^\s)\]\"'<>]*",
    re.IGNORECASE,
)
_RAW_GIT_RE = re.compile(
    r"(?:https?://)?(?:raw\.githubusercontent\.com|codeload\.github\.com)"
    r"/[^\s)\]\"'<>]*",
    re.IGNORECASE,
)
_HABR_RE = re.compile(r"(?:https?://)?(?:www\.)?habr\.com/users/[^\s)\]\"'<>]*", re.IGNORECASE)
_ANY_URL_RE = re.compile(r"(?:https?://|www\.)[^\s)\]\"'<>]+", re.IGNORECASE)
# Строки авторства СТУДЕНТА — заменяются целиком.
# Разделитель (`:`, `-`, `—`) больше НЕ обязателен: «Выполнила студентка группы
# М8О-307Б Довженко» — тоже подпись автора. Префикс `_LINE_PREFIX` пропускает
# маркеры комментариев и нумерацию («2 * Студент гр. …»).
_STUDENT_LABEL_RE = re.compile(
    _LINE_PREFIX
    + r"(?:(?:работу\s+)?выполнил(?:а|и)?"
    r"|студент(?:ка|ки|ы|ов|ам|ами)?"
    r"|автор(?:ы)?(?:\s+работы)?"
    r"|исполнитель"
    r"|ст\.?\s*группы"
    r"|группа"
    r"|учебная\s+группа"
    r"|студенческий\s+билет"
    r"|номер\s+студенческого\s+билета"
    r"|№\s*студ(?:енческого)?\.?\s*билета"
    r"|шифр(?:\s+группы)?)\b",
    re.IGNORECASE,
)

# Строки, которые трогать НЕЛЬЗЯ: это преподаватель/руководитель.
_TEACHER_LINE_RE = re.compile(
    r"^[ \t]*(?:проверил(?:а|и)?|преподаватель|научный\s+руководитель|руководитель"
    r"|рецензент|консультант|заведующий\s+кафедрой|доцент|профессор|автор\s+пособия)\b",
    re.IGNORECASE | re.MULTILINE,
)

_PERSON_INITIALS_RE = re.compile(
    r"(?<![\wА-Яа-яЁё])[А-ЯЁ][а-яё\-]{1,20}\s+[А-ЯЁ]\.\s*[А-ЯЁ]?\.?"
)
_PERSON_FULL_RE = re.compile(
    r"(?<![\wА-Яа-яЁё])[А-ЯЁ][а-яё\-]{1,20}\s+[А-ЯЁ][а-яё\-]{1,20}"
    r"\s+[А-ЯЁ][а-яё\-]{1,20}(?![\wА-Яа-яЁё])"
)
#: Маркеры ПДн (по строкам, кроме преподавательских) — для `_strict_pass`/`residual_pii`.
#: Фамилии, найденные аудитом 11.12.2026 в `document_chunks`; маскируются без учёта
#: регистра (в словарных словоформах встречаются строчными).
_KNOWN_LEAKED_SURNAMES_RE = re.compile(
    r"(?<![А-Яа-яЁё])(?:клименко|довженко)", re.IGNORECASE
)
_PII_MARKERS = (
    _EMAIL_RE,
    _PHONE_RE,
    _TELEGRAM_RE,
    _NICK_RE,
    _SOCIAL_RE,
    _GIT_RE,
    _RAW_GIT_RE,
    _HABR_RE,
    _GROUP_FULL_RE,
    _PERSON_INITIALS_RE,
)
#: Слова-«не-фамилии»: чтобы очистка заголовка не убила полезное название.
_TITLE_KEEP_WORDS = frozenset(
    {
        "лабораторная", "лабораторные", "лабораторный", "лабораторных", "лекции",
        "лекция", "конспект", "конспекты", "курсовая", "курсовой", "курсовые",
        "отчет", "отчёт", "отчеты", "реферат", "контрольная", "домашняя", "задание",
        "работа", "работы", "пособие", "пособия", "учебник", "методичка",
        "методические", "методическое", "методических", "указания", "семинар",
        "практика", "практикум", "тесты", "билеты", "экзамен", "вариант", "часть",
        "том", "тема", "программа", "журнал", "сборник", "задачи", "решения",
        "ответы", "шпаргалка", "типовой", "расчет", "расчёт", "итоговый", "введение",
        "основы", "теория", "практические", "самостоятельная", "содержание",
        "учебный", "учебные", "учебное", "материал", "материалы", "практическая",
        "экзаменационные", "домашнее", "задания", "лекций", "семинары", "книга",
        "альбом", "плакаты", "схемы", "рисунки", "курс", "курса", "раздел", "глава",
        "приложение", "приложения", "зачет", "зачёт", "сессия", "контрольные",
        # Фаза 13: маркеры фото-материалов не должны приниматься за фамилию.
        "фото", "скан", "сканы", "фотоматериал", "фотоматериалы", "страница",
        "страницы", "стр",
        # Частые заголовки документов — их нельзя принимать за фамилию.
        "введение", "заключение", "содержание", "оглавление", "литература",
        "аннотация", "таблица", "рисунок", "формула", "выводы", "список", "цель",
        "задачи", "москва", "институт", "кафедра", "группа", "примеры", "данные",
        "метод", "методы", "итого", "всего", "раздел", "глава", "тема", "вариант",
        # Лабораторные заголовки и служебный префикс чанка.
        "дано", "найти", "решение", "ответ", "вывод", "ход", "приборы", "установка",
        "схема", "результаты", "расчеты", "обработка", "погрешность", "наблюдения",
        "измерения", "вопросы", "предмет", "документ", "общее", "лаборатория",
        # Слова-метки (не фамилии).
        "студент", "студенты", "студента", "студентка", "студентки", "группы", "групп",
    }
)

_FILENAME_KINDS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"лр|лабораторн|лаб(?![оа-я])", re.IGNORECASE), "Лабораторная_работа"),
    (re.compile(r"практик|семинар|пз\b", re.IGNORECASE), "Практическая_работа"),
    (re.compile(r"лекц|лекция", re.IGNORECASE), "Лекция"),
    (re.compile(r"конспект", re.IGNORECASE), "Конспект"),
    (re.compile(r"курсов(ая|ой|ик)", re.IGNORECASE), "Курсовая_работа"),
    (re.compile(r"билет|экзамен", re.IGNORECASE), "Экзаменационные_билеты"),
    (re.compile(r"контрольн|типов(ик|ой)", re.IGNORECASE), "Контрольная_работа"),
    (re.compile(r"домашн|дз\b", re.IGNORECASE), "Домашнее_задание"),
    (re.compile(r"реферат", re.IGNORECASE), "Реферат"),
    (re.compile(r"отч[её]т", re.IGNORECASE), "Отчёт"),
    (re.compile(r"методич|пособи|учебник|учебное", re.IGNORECASE), "Учебное_пособие"),
)
_NUMBER_IN_NAME_RE = re.compile(r"(?:№|no\.?|num)?\s*[-_ ]?(\d{1,2})(?!\d)", re.IGNORECASE)


def _sub_identity(text: str, owner_login: str, repo_name: str) -> str:
    """Вырезает ник владельца репозитория и название репы (в любом регистре)."""
    result = text
    for token in (owner_login, repo_name):
        value = (token or "").strip()
        if len(value) < 3:
            continue
        result = re.sub(
            rf"(?<![\w\-]){re.escape(value)}(?![\w\-])", REDACTED, result, flags=re.IGNORECASE
        )
    return result


def looks_like_person(line: str) -> bool:
    """Похожа ли строка на «Иванов И.И.» / «Иванов Иван Иванович»."""
    # Точки инициалов НЕ срезаем: иначе «И.И.» превращается в «И.И» и не распознаётся.
    text = (line or "").strip().strip(";:,")
    if not text or len(text) > 60:
        return False
    tokens = [token for token in re.split(r"\s+", text) if token]
    if not 2 <= len(tokens) <= 4:
        return False
    if any(len(token) > 20 for token in tokens):
        return False
    initials = sum(
        1 for token in tokens if re.fullmatch(r"(?:[А-ЯЁA-Z]\.){1,3}", token)
    )
    words = sum(
        1 for token in tokens if re.fullmatch(r"[А-ЯЁA-Z][а-яёa-z\-]+", token)
    )
    return (initials >= 1 and words >= 1) or words >= 3


def _redact_names_after_labels(lines: list[str]) -> list[str]:
    """После затёртой строки авторства гасит ФИО на следующей(их) строке(ах).

    В PDF/DOCX подпись часто разорвана переносом: `Выполнил:` и на следующей
    строке — `Иванов И.И.`. Строки преподавателя (`Проверил:`) не трогаем.
    """
    result = list(lines)
    budget = 0
    for index, line in enumerate(result):
        if _TEACHER_LINE_RE.match(line):
            budget = 0
            continue
        if line.strip() == REDACTED:
            budget = 2
            continue
        if budget > 0 and line.strip():
            if looks_like_person(line):
                result[index] = REDACTED
                budget -= 1
                continue
            budget = 0
    return result


def _line_is_student_identity(line: str) -> bool:
    """Строка — подпись автора-студента, а не фраза «студенты выполняют…»."""
    without_label = _STUDENT_LABEL_RE.sub("", line, count=1)
    if not without_label.strip():
        return False
    if _GROUP_FULL_RE.search(line):
        return True
    if _PERSON_INITIALS_RE.search(without_label) or _PERSON_FULL_RE.search(without_label):
        return True
    # Разделитель сразу после метки («Студент: …»), а не дефис в середине текста.
    return bool(re.match(r"\s*[:：\-–—]", without_label))


def _mask_links_and_contacts(text: str) -> str:
    """Ссылки на личные профили и контакты — вырезаются везде, в т.ч. у преподавателя."""
    text = _RAW_GIT_RE.sub(REDACTED, text)
    text = _GIT_RE.sub(REDACTED, text)
    text = _TELEGRAM_RE.sub(REDACTED, text)
    text = _SOCIAL_RE.sub(REDACTED, text)
    text = _HABR_RE.sub(REDACTED, text)
    text = _EMAIL_RE.sub(REDACTED, text)
    text = _PHONE_RE.sub(REDACTED, text)
    return _NICK_RE.sub(REDACTED, text)


def _is_surname_line(line: str) -> bool:
    """Строка целиком — фамилия (или «Фамилия И.О.») на титульнике/в подписи.

    Ловит отдельную строку «Довженко» без метки и инициалов (она попадала
    в `document_chunks`, аудит P0-1). Заголовки документов («Введение»,
    «Лабораторная работа») не трогаем — они в `_TITLE_KEEP_WORDS`.
    """
    text_value = (line or "").strip().strip(".,;:()[]«»\"'")
    if not text_value or len(text_value) > 40:
        return False
    tokens = text_value.split()
    if not 1 <= len(tokens) <= 3:
        return False
    for token in tokens:
        core = token.rstrip(".")
        if _PERSON_INITIALS_RE.fullmatch(core):
            continue
        if not re.fullmatch(r"[А-ЯЁ][а-яё\-]{2,19}", core):
            return False
        if core.lower() in _TITLE_KEEP_WORDS:
            return False
    return True


def _mask_persons(text: str) -> str:
    """ФИО/инициалы — только для строк без метки преподавателя."""
    text = _PERSON_FULL_RE.sub(REDACTED, text)
    return _PERSON_INITIALS_RE.sub(REDACTED, text)


def _strict_pass(text: str) -> str:
    """Второй проход: строки с остаточными ПДн гасятся целиком (кроме преподавательских)."""
    result: list[str] = []
    for line in text.split("\n"):
        if _TEACHER_LINE_RE.match(line):
            result.append(line)
            continue
        result.append(REDACTED if any(pattern.search(line) for pattern in _PII_MARKERS) else line)
    return "\n".join(result)


def residual_pii(text: str) -> list[str]:
    """Категории оставшихся ПДн (без самих значений) — для логов и проверок."""
    if not text:
        return []
    categories = (
        ("email", _EMAIL_RE),
        ("phone", _PHONE_RE),
        ("telegram", _TELEGRAM_RE),
        ("nick", _NICK_RE),
        ("social", _SOCIAL_RE),
        ("git", _GIT_RE),
        ("group", _GROUP_FULL_RE),
        ("person", _PERSON_INITIALS_RE),
    )
    hits: list[str] = []
    for line in str(text).split("\n"):
        if _TEACHER_LINE_RE.match(line):
            continue
        for name, pattern in categories:
            if name not in hits and pattern.search(line):
                hits.append(name)
        if "person" not in hits and _is_surname_line(line):
            hits.append("person")
    return hits


def contains_pii(text: str) -> bool:
    """Есть ли в тексте контакты/ссылки на личные профили/шифр группы/ФИО."""
    return bool(residual_pii(text))


def sanitize_text(
    text: str,
    *,
    owner_login: str = "",
    repo_name: str = "",
    redact_student_names: bool = True,
    strict: bool = False,
) -> str:
    """Очищает текст студенческого материала от ПДн, сохраняя строки преподавателя."""
    if not text:
        return ""

    lines = str(text).replace("\r\n", "\n").replace("\r", "\n").split("\n")
    cleaned: list[str] = []
    teacher_budget = 0
    for line in lines:
        if _TEACHER_LINE_RE.match(line):
            # Строку преподавателя сохраняем (контакты из неё всё равно вычистятся ниже).
            # Если ФИО не попало в эту строку («Проверил:»), следующие 1-2 строки — его.
            teacher_budget = (
                0 if _PERSON_INITIALS_RE.search(line) or _PERSON_FULL_RE.search(line) else 2
            )
            cleaned.append(_mask_links_and_contacts(line))
            continue
        if teacher_budget > 0 and line.strip() and looks_like_person(line):
            teacher_budget -= 1
            cleaned.append(_mask_links_and_contacts(line))
            continue
        teacher_budget = 0
        if _is_surname_line(line):
            # Отдельная строка-фамилия на титульнике («Довженко») — в RAG её нельзя.
            cleaned.append(REDACTED)
            continue
        if _STUDENT_LABEL_RE.match(line) and _line_is_student_identity(line):
            cleaned.append(REDACTED)
            continue
        masked = _mask_persons(_mask_links_and_contacts(line))
        if len(masked.strip()) <= 80:
            # Короткие строки — титульник/заголовки: убираем и одиночную фамилию
            # («ЛР4 6 Довженко»), которая иначе попадала в RAG.
            masked = _strip_lone_surnames(masked)
        cleaned.append(masked)

    if redact_student_names:
        cleaned = _redact_names_after_labels(cleaned)

    result = _GROUP_FULL_RE.sub(REDACTED, "\n".join(cleaned))
    result = _KNOWN_LEAKED_SURNAMES_RE.sub(REDACTED, result)
    if strict:
        result = _strict_pass(result)
    return _sub_identity(result, owner_login, repo_name)


def _strip_lone_surnames(text: str) -> str:
    """Убирает одиночные фамилии из заголовка/имени файла.

    «ЛР4 6 Довженко» → «ЛР4 6»; слово сохраняется, если оно из
    `_TITLE_KEEP_WORDS` или стоит перед строчным словом (это прилагательное:
    «Курсовая работа по Фундаментальной информатике»).
    """

    def _keep(match: re.Match[str]) -> str:
        word = match.group(0)
        return word if word.lower() in _TITLE_KEEP_WORDS else " "

    return re.sub(
        r"(?<![\wА-Яа-яЁё\-])[А-ЯЁ][а-яё\-]{2,19}(?![\wА-Яа-яЁё\-])(?!\s+(?:[а-яё]|\())",
        _keep,
        text,
    )


_LAB_TITLE_RE = re.compile(r"^\s*лр\s*[№\-–—]?\s*(\d{1,3})(?!\d)", re.IGNORECASE)
_LECTURE_TITLE_RE = re.compile(r"^\s*лекц\w*\s*[№\-–—]?\s*(\d{1,3})(?!\d)", re.IGNORECASE)
#: Фаза 23 (P1-5): короткий шифр группы без префикса института («409B», «211Б-23»).
_GROUP_SHORT_RE = re.compile(
    r"(?<![0-9A-Za-zА-Яа-яЁё])\d{3}[A-ZА-ЯЁ](?:[-–]\d{2})?(?![0-9A-Za-zА-Яа-яЁё])"
)
#: Латинские слова, которые НЕ являются фамилией студента (технологии/предметы).
_LATIN_TITLE_KEEP_WORDS = frozenset(
    {
        "python", "java", "kotlin", "scala", "linux", "matlab", "mathcad", "excel",
        "word", "powerpoint", "django", "react", "docker", "unity", "blender",
        "arduino", "verilog", "ansys", "pascal", "delphi", "windows", "office",
        "github", "gitlab", "google", "chrome", "firefox", "android", "postgres",
        "postgresql", "mysql", "redis", "kubernetes", "solidworks", "kompas",
        "json", "yaml", "html", "node", "vite", "git", "sql", "html5", "css3",
        "math", "physics", "chemistry", "biology", "history", "economics",
        "statistics", "mechanics", "optics", "electronics", "algorithms",
        "structures", "databases", "calculus", "algebra", "geometry", "english",
    }
)
#: Фамилии студентов, найденные аудитом 2026-12-16 в `anonymous-source` заголовках
#: (латиница/нижний регистр: `11 sorokin`, `Esmedlyaev`, `Lyabina`). Маскируются
#: безусловно — в отличие от общей эвристики `_strip_latin_surnames`.
_KNOWN_LEAKED_LATIN_RE = re.compile(
    r"(?i)(?<![a-z])(?:esmedlyaev|esmedlyev|esmsedlyev|lyabina|sorokin)(?![a-z])"
)
#: Контекст, в котором латинское слово в заголовке — фамилия студента:
#: маркер лабораторной/курсовой (`LR5`, `Lab1`, `KP …`). Без маркера латинские
#: слова не трогаем, иначе страдают обычные английские названия
#: («Educational system in Finland», «Present Simple»).
_LATIN_NAME_CONTEXT_RE = re.compile(
    r"(?i)(?:^|[\s(\[])(?:lr|lab|kp|kr)\s*[№_\-–—]?\s*\d{0,3}(?!\w)"
)
#: «LR5 Esmedlyaev», «lab8 Отчет», «Lab1 report» → «Лабораторная работа N».
_LATIN_LAB_TITLE_RE = re.compile(
    r"^\s*(?:lr|lab)\s*[№_\-–—]?\s*(\d{1,3})(?!\d)(.*)$", re.IGNORECASE | re.DOTALL
)
#: «KP Lyabina 409B», «KP report» → «Курсовой проект».
_LATIN_KP_TITLE_RE = re.compile(r"^\s*(?:kp|kr)(?![A-Za-z])(.*)$", re.IGNORECASE | re.DOTALL)
#: «12 Sorokin Proto» (только номер + 1–2 латинских слова) → «Лабораторная работа 12».
_NUM_LATIN_LAB_RE = re.compile(
    r"^\s*(\d{1,3})\s+[A-Z][a-z'\-]{3,24}(?:\s+[A-Z][a-z'\-]{3,24})?\s*$"
)


def _strip_latin_surnames(text: str) -> str:
    """Убирает латинские фамилии студентов («Esmedlyaev», «Lyabina»).

    Слова из `_LATIN_TITLE_KEEP_WORDS` (`Python`, `Linux`, `Excel`…) остаются.
    """

    def _keep(match: re.Match[str]) -> str:
        word = match.group(0)
        return word if word.lower() in _LATIN_TITLE_KEEP_WORDS else " "

    return re.sub(
        r"(?<![A-Za-zА-Яа-яЁё0-9_])[A-Z][a-z'\-]{3,24}(?![A-Za-zА-Яа-яЁё0-9_])",
        _keep,
        text,
    )


def _drop_leading_latin_word(text: str) -> str:
    """Отбрасывает первое латинское слово после маркера (`Esmedlyaev`, `report`)."""
    raw = str(text or "")
    match = re.match(r"^\s*([A-Za-z][A-Za-z'\-]{2,24})\b(.*)$", raw, re.DOTALL)
    if not match:
        return raw
    if match.group(1).lower() in _LATIN_TITLE_KEEP_WORDS:
        return raw
    return match.group(2)


def _canonical_lab_title(value: str) -> str:
    """«ЛР4 6» / «лр №7» / «LR5 Esmedlyaev» → канонический заголовок без фамилии."""
    match = _LAB_TITLE_RE.match(value)
    if match:
        return f"Лабораторная работа {int(match.group(1))}"
    match = _LECTURE_TITLE_RE.match(value)
    if match:
        return f"Лекция {int(match.group(1))}"
    match = _NUM_LATIN_LAB_RE.match(value)
    if match:
        return f"Лабораторная работа {int(match.group(1))}"
    match = _LATIN_LAB_TITLE_RE.match(value)
    if match:
        tail = _drop_leading_latin_word(match.group(2) or "").strip(" .,:;-–—")
        suffix = f" {tail}" if tail else ""
        return f"Лабораторная работа {int(match.group(1))}{suffix}"
    match = _LATIN_KP_TITLE_RE.match(value)
    if match:
        rest = match.group(1) or ""
        number_match = re.match(r"\s*[№_\-–—]?\s*(\d{1,2})(?!\d)", rest)
        if number_match:
            number = f" {int(number_match.group(1))}"
            tail = rest[number_match.end() :]
        else:
            number = ""
            tail = _drop_leading_latin_word(rest)
        tail = tail.strip(" .,:;-–—")
        suffix = f" {tail}" if tail else ""
        return f"Курсовой проект{number}{suffix}"
    return value


def sanitize_title(title: str, *, owner_login: str = "", repo_name: str = "") -> str:
    """Публичный заголовок: без ФИО студента, шифра группы, ника и ссылок."""
    value = fix_mojibake(str(title or ""))
    value = _ANY_URL_RE.sub(" ", value)
    value = _TELEGRAM_RE.sub(" ", value)
    value = _NICK_RE.sub(" ", value)
    value = _EMAIL_RE.sub(" ", value)
    value = _GROUP_FULL_RE.sub(" ", value)
    value = _GROUP_SHORT_RE.sub(" ", value)
    value = _KNOWN_LEAKED_LATIN_RE.sub(" ", value)
    value = _sub_identity(value, owner_login, repo_name)
    value = _PERSON_FULL_RE.sub(" ", value)
    value = _PERSON_INITIALS_RE.sub(" ", value)
    value = _strip_lone_surnames(value)
    if _LATIN_NAME_CONTEXT_RE.search(value):
        value = _strip_latin_surnames(value)
    value = re.sub(r"[_]+", " ", value)
    value = re.sub(r"[\s\-–—·•|]+", " ", value).strip(" .,:;-–—")
    value = re.sub(r"\s{2,}", " ", value)
    value = _canonical_lab_title(value)
    if re.fullmatch(r"\d{1,3}", value or ""):
        value = "Учебный материал"
    return value[:200] or "Учебный материал"


def sanitize_filename(name: str, *, owner_login: str = "", repo_name: str = "") -> str:
    """Имя файла без ФИО/группы/ника: `ЛР3_Иванов_М8О-211Б-23.pdf` → `Лабораторная_работа_3.pdf`."""
    raw = fix_mojibake(str(name or "")).replace("\\", "/").rsplit("/", 1)[-1].strip()
    stem = raw
    extension = ""
    if "." in raw:
        stem, tail = raw.rsplit(".", 1)
        cleaned_tail = re.sub(r"[^A-Za-z0-9]", "", tail).lower()
        extension = f".{cleaned_tail}" if cleaned_tail else ""

    stem = _ANY_URL_RE.sub(" ", stem)
    stem = _NICK_RE.sub(" ", stem)
    stem = _GROUP_FULL_RE.sub(" ", stem)
    stem = _GROUP_SHORT_RE.sub(" ", stem)
    stem = _sub_identity(stem, owner_login, repo_name)
    stem = _PERSON_FULL_RE.sub(" ", stem)
    stem = _PERSON_INITIALS_RE.sub(" ", stem)
    stem = _strip_lone_surnames(stem)
    if _LATIN_NAME_CONTEXT_RE.search(stem):
        stem = _strip_latin_surnames(stem)

    label = "Учебный_материал"
    for pattern, value in _FILENAME_KINDS:
        if pattern.search(stem):
            label = value
            break

    number_match = _NUMBER_IN_NAME_RE.search(stem)
    suffix = f"_{int(number_match.group(1))}" if number_match else ""
    return f"{label}{suffix}{extension}"


def neutral_description() -> str:
    """Публичное описание для любого студенческого архива — без URL и ника."""
    return NEUTRAL_STUDENT_DESCRIPTION


def has_useful_text(text: str, minimum: int = MIN_USEFUL_TEXT_CHARS) -> bool:
    """Достаточно ли содержательного текста (отсекает сканы и пустышки)."""
    compact = re.sub(r"\s+", " ", str(text or "")).strip()
    return len(compact) >= max(1, minimum)


# --- PDF ------------------------------------------------------------------------

def pdf_text(data: bytes) -> str:
    """Текстовый слой PDF через `pypdf` (ленивый импорт: модуль лёгкий)."""
    from pypdf import PdfReader  # noqa: PLC0415 — импорт только при работе с PDF

    reader = PdfReader(io.BytesIO(data))
    parts: list[str] = []
    for page in reader.pages:
        try:
            parts.append(page.extract_text() or "")
        except Exception:  # noqa: BLE001 — битая страница не должна ронять очистку
            continue
    return "\n\n".join(part for part in parts if part.strip())


def sanitize_pdf_bytes(data: bytes, *, title: str = "") -> bytes | None:
    """Обнуляет метаданные PDF (`Author`, `Creator`, `Producer`, `Title`, `Subject`).

    Реальная закраска текста внутри бинарного PDF требует PyMuPDF, которого в
    образе `scraper` нет (пересборка запрещена) — поэтому для студенческих PDF
    мы сохраняем не сам PDF, а очищенный `.md` (см. `adapters/github_mai.py`).
    Эта функция нужна, если PDF всё же отдаётся как файл.
    """
    try:
        from pypdf import PdfReader, PdfWriter  # noqa: PLC0415

        reader = PdfReader(io.BytesIO(data))
        writer = PdfWriter()
        for page in reader.pages:
            writer.add_page(page)
        writer.add_metadata(
            {
                "/Title": sanitize_title(title) or "Учебный материал",
                "/Author": "",
                "/Subject": "",
                "/Creator": "",
                "/Producer": "",
                "/Keywords": "",
            }
        )
        buffer = io.BytesIO()
        writer.write(buffer)
        return buffer.getvalue()
    except Exception:  # noqa: BLE001 — не смогли почистить метаданные → файл не отдаём
        return None


# --- DOCX -----------------------------------------------------------------------

_W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
_CORE_PART = "docProps/core.xml"
_CORE_NS = "http://schemas.openxmlformats.org/package/2006/metadata/core-properties"
_DCTERMS_NS = "http://purl.org/dc/terms/"
_DC_NS = "http://purl.org/dc/elements/1.1/"


def _docx_paragraph_text(paragraph: Any) -> str:
    parts: list[str] = []
    for node in paragraph.iter():
        if node.tag == f"{{{_W_NS}}}t":
            parts.append(node.text or "")
        elif node.tag == f"{{{_W_NS}}}tab":
            parts.append("\t")
        elif node.tag in (f"{{{_W_NS}}}br", f"{{{_W_NS}}}cr"):
            parts.append("\n")
    return "".join(parts)


def docx_text(data: bytes) -> str:
    """Текст DOCX стандартной библиотекой (`zipfile` + XML), без `python-docx`."""
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        names = set(archive.namelist())
        if "word/document.xml" not in names:
            raise ValueError("в архиве нет word/document.xml — это не DOCX")
        root = ET.fromstring(archive.read("word/document.xml"))
        paragraphs = [_docx_paragraph_text(node) for node in root.iter(f"{{{_W_NS}}}p")]
        if "word/header1.xml" in names:
            try:
                header = ET.fromstring(archive.read("word/header1.xml"))
                paragraphs += [
                    _docx_paragraph_text(node) for node in header.iter(f"{{{_W_NS}}}p")
                ]
            except ET.ParseError:
                pass
    return "\n\n".join(item.strip() for item in paragraphs if item.strip())


def _empty_core_properties() -> bytes:
    """Пустой `docProps/core.xml`: `author`, `lastModifiedBy`, `comments` обнулены."""
    return (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
        f'<cp:coreProperties xmlns:cp="{_CORE_NS}" xmlns:dc="{_DC_NS}" '
        f'xmlns:dcterms="{_DCTERMS_NS}" '
        'xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance">'
        "<dc:title>Учебный материал</dc:title>"
        "<dc:creator></dc:creator>"
        "<cp:lastModifiedBy></cp:lastModifiedBy>"
        "<dc:description></dc:description>"
        "</cp:coreProperties>"
    ).encode("utf-8")


def sanitize_docx_bytes(data: bytes) -> bytes | None:
    """Пересобирает DOCX с обнулёнными метаданными (остальные части без изменений)."""
    try:
        source = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile:
        return None
    try:
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as target:
            for item in source.infolist():
                payload = source.read(item.filename)
                if item.filename == _CORE_PART:
                    payload = _empty_core_properties()
                target.writestr(item, payload)
        return buffer.getvalue()
    except Exception:  # noqa: BLE001
        return None
    finally:
        source.close()


# --- Разбор источника -----------------------------------------------------------

def is_anonymous_source(source: dict[str, Any] | None) -> bool:
    """Включён ли для источника строгий режим анонимизации студентов."""
    config = (source or {}).get("config_json") or {}
    return bool(config.get(ANONYMIZE_FLAG))


__all__ = [
    "ANONYMIZE_FLAG",
    "MIN_USEFUL_TEXT_CHARS",
    "NEUTRAL_STUDENT_DESCRIPTION",
    "REDACTED",
    "contains_pii",
    "docx_text",
    "extract_institute_number",
    "fix_mojibake",
    "has_useful_text",
    "institute_from_department",
    "is_anonymous_source",
    "looks_like_person",
    "neutral_description",
    "pdf_text",
    "residual_pii",
    "sanitize_docx_bytes",
    "sanitize_filename",
    "sanitize_pdf_bytes",
    "sanitize_text",
    "sanitize_title",
]
