"""Обезличивание студенческих материалов на стороне backend (Фаза 6).

Двойная защита: `scraper` уже чистит файл и поля перед заливкой, но `worker`
повторно прогоняет извлечённый текст через этот санитайзер **до записи чанков**
в `document_chunks` — чтобы в векторный поиск и ответы ИИ не попадали ФИО,
контакты и ссылки на личные профили студентов.

Модуль без тяжёлых зависимостей (только стандартная библиотека): его можно
проверять отдельным процессом (`python -m tests.test_privacy`) — как
`app.services.extractors`, без torch.
"""
from __future__ import annotations

import re

#: Технический тег материала из студенческого архива. В UI/API не показывается.
ANONYMOUS_TAG = "anonymous-source"
#: Служебные теги, которые не должны попадать в публичные ответы API.
INTERNAL_TAGS = frozenset({ANONYMOUS_TAG})

REDACTED = "[скрыто]"

_EMAIL_RE = re.compile(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}")
_PHONE_RE = re.compile(
    r"(?<!\d)(?:\+7|8)[\s\-().]*\d{3}[\s\-().]*\d{3}[\s\-]*\d{2}[\s\-]*\d{2}(?!\d)"
)
_TELEGRAM_RE = re.compile(
    r"(?:https?://)?(?:www\.)?(?:t\.me|telegram\.me)/[A-Za-z0-9_+\-]+", re.IGNORECASE
)
_NICK_RE = re.compile(r"(?<![\w@])@[A-Za-z0-9_]{4,32}\b")
_SOCIAL_RE = re.compile(
    r"(?:https?://)?(?:www\.|m\.)?(?:vk\.com|vk\.ru|ok\.ru|instagram\.com|tiktok\.com"
    r"|facebook\.com|youtu\.be|youtube\.com/(?:@|channel/|user/))/[^\s)\]\"'<>]*",
    re.IGNORECASE,
)
_GIT_RE = re.compile(
    r"(?:https?://)?(?:www\.)?(?:github\.com|gitlab\.com|bitbucket\.org"
    r"|raw\.githubusercontent\.com|codeload\.github\.com|habr\.com/users)/[^\s)\]\"'<>]*",
    re.IGNORECASE,
)
# --- Шифры учебных групп МАИ -----------------------------------------------------
# Год в конце НЕ обязателен: в студенческих конспектах встречаются «М8О-307Б»,
# «М8О-407Б», «Т3О-205» без последних двух цифр. Раньше такие коды проходили в
# RAG и попадали в ответы ИИ (аудит 11.12.2026, P0-1).
# W0-01 (P0-07/P0-09): шифр матчится ЦЕЛИКОМ — раньше суффикс `[А-ЯЁ]?` брал
# одну букву и оставлял хвосты (`М30-111Б` + `В-25`, `М40-103` + `.БВ-25`),
# а `1МО-105Б` (OCR-перестановка) и `8О-307Б` (без буквы М) не ловились вовсе.
#: Вариант A: префикс `М`/`Т` (или OCR `1М`) + отделение + дефис + номер.
#: Буквенный суффикс пишется слитно с номером или через точку (`103.БВ`), чтобы
#: не захватывать следующее слово в строке (`Т3О-205 для`, `М8О-101 курс`).
_GROUP_VARIANT_A = (
    r"(?:[МMТT]\s*(?:1[0-24]|[1-9])|(?:1[0-24]|[1-9])\s*[МM])\s*[ОOо0ВBвЗ3]\s*[-–—]\s*"
    r"\d{2,3}(?:\.\d{1,2})?(?:\.?[А-ЯЁA-Zа-яё]{1,4}(?![А-ЯЁA-Zа-яё]))?"
    r"(?:\s*[-–—]\s*\d{2,4}(?!\d))?"
)
#: Вариант B: без буквы `М`/`Т` (`8О-307Б`, `7О-307С-18`) — строго 3 цифры и
#: слитный буквенный суффикс 1–4 буквы: `O-10`, `В-25`, `220В`, `3В - 220 В`
#: (обозначения физики/математики) под правило не попадают.
_GROUP_VARIANT_B = (
    r"(?:1[0-24]|[1-9])\s*[ОOВB]\s*[-–—]\s*\d{3}\.?[А-ЯЁA-Zа-яё]{1,4}(?![А-ЯЁA-Zа-яёa-z])"
    r"(?:\s*[-–—]\s*\d{2,4}(?!\d))?"
)
#: Вариант C (исторический): «М8О», «М8О 307Б», «Т3О-205» без года/дефиса.
_GROUP_VARIANT_C = (
    r"[МMТT]\s*\d{1,2}\s*[ОOо0](?![\d])\s*"
    r"(?:[-–—]?\s*\d{2,3}\s*[А-ЯЁA-Zа-яё]?)?"
    r"(?:[-–—]?\s*\d{2}(?![\d]))?"
)
_GROUP_ANY_RE = re.compile(
    r"(?<![0-9A-Za-zА-Яа-яЁё])(?:"
    + _GROUP_VARIANT_A
    + "|"
    + _GROUP_VARIANT_B
    + "|"
    + _GROUP_VARIANT_C
    + ")"
)
#: Короткий шифр группы без префикса института: «409B», «211Б-23» (аудит P1-5).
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

#: Префикс строки: маркеры комментариев кода и нумерация (`2 * `, `//`, `#`, `/*`, `12.`).
_LINE_PREFIX = r"^[ \t]*(?:(?:/{2,}|\*|/\*+|#|\d{1,3}\s*[.)*])\s*)*"

#: Метка авторства студента. Разделитель (`:`, `-`, `—`) теперь НЕ обязателен —
#: строка «Выполнила студентка группы М8О-307Б Довженко» тоже должна ловиться.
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
#: Строки преподавателя/рецензента — их НЕ трогаем (это официальные авторы).
_TEACHER_LINE_RE = re.compile(
    r"^[ \t]*(?:проверил(?:а|и)?|преподаватель|научный\s+руководитель|руководитель"
    r"|рецензент|консультант|заведующий\s+кафедрой|доцент|профессор|автор\s+пособия)\b",
    re.IGNORECASE | re.MULTILINE,
)

# --- ФИО ------------------------------------------------------------------------
#: «Иванов И.И.», «Клименко В. М.» — инициалы могут стоять через пробел.
_PERSON_INITIALS_RE = re.compile(
    r"(?<![\wА-Яа-яЁё])[А-ЯЁ][а-яё\-]{1,20}\s+[А-ЯЁ]\.\s*[А-ЯЁ]?\.?"
)
#: «Иванов Иван Иванович».
_PERSON_FULL_RE = re.compile(
    r"(?<![\wА-Яа-яЁё])[А-ЯЁ][а-яё\-]{1,20}\s+[А-ЯЁ][а-яё\-]{1,20}"
    r"\s+[А-ЯЁ][а-яё\-]{1,20}(?![\wА-Яа-яЁё])"
)
#: Фамилия сразу после «гр.» / «группы» / «студент» / «выполнил» / «[скрыто]».
_SURNAME_AFTER_LABEL_RE = re.compile(
    r"(?P<lead>(?i:гр\.|группы|группа|студент(?:ка|ки|ы)?|выполнил(?:а|и)?"
    r"|автор(?:ы)?)[\s.:,\-–—]*)"
    r"(?P<name>[А-ЯЁ][а-яё\-]{2,20}(?:\s+[А-ЯЁ]\.(?:\s*[А-ЯЁ]\.)?)?)"
)
#: Маркеры ПДн для быстрой проверки «есть ли что скрывать» (по строкам, кроме
#: преподавательских: `Проверил: Петров П.П.` — легитимный автор, а не утечка).
#: Фамилии, которые сквозные аудиты 11.12.2026 и W0-01 нашли в `document_chunks` и Vision.
#: Маскируются без учёта регистра: в словарных словоформах они встречаются строчными.
_KNOWN_LEAKED_SURNAMES_RE = re.compile(
    r"(?<![A-Za-zА-Яа-яЁё])(?:клименко|довженко|рыбоненко|рябинин[аоуы]?|мазурин[аойуы]?)(?![A-Za-zА-Яа-яЁё])",
    re.IGNORECASE,
)
_PII_MARKERS = (
    _EMAIL_RE,
    _PHONE_RE,
    _TELEGRAM_RE,
    _NICK_RE,
    _SOCIAL_RE,
    _GIT_RE,
    _GROUP_ANY_RE,
    _PERSON_INITIALS_RE,
)
#: Слова-«не-фамилии»: нужны, чтобы при очистке заголовка/имени файла не убить
#: полезную часть названия («Лабораторная работа» ≠ «Лабораторнов»).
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


def public_tags(tags: list[str] | None) -> list[str]:
    """Теги для публичного API: без служебных маркеров (`anonymous-source`)."""
    return [str(tag) for tag in (tags or []) if str(tag) not in INTERNAL_TAGS]


#: Плейсхолдеры пустоты, которые приходят из форм/скраперов и не должны
#: сохраняться в публичных полях (`teacher='[пусто]'`, `discipline='-'`).
PLACEHOLDER_VALUES = frozenset(
    {
        "",
        "-",
        "—",
        "–",
        "пусто",
        "[пусто]",
        "(пусто)",
        "нет",
        "none",
        "null",
        "n/a",
        "na",
        "undefined",
        "не указан",
        "не указано",
        "неизвестно",
    }
)


def clean_placeholder(value: str | None) -> str:
    """`[пусто]` / `пусто` / `-` / `None` / `null` / `N/A` → пустая строка (M-3).

    Аудит Фазы 10: в библиотеке встречались `teacher='[пусто]'` и `discipline='-'`.
    Плейсхолдер нормализуется до `""`, а хранилище пишет `NULL`.
    """
    text = str(value or "").strip()
    return "" if text.lower() in PLACEHOLDER_VALUES else text


def mask_contacts(text: str) -> str:
    """Публичная обёртка: e-mail, телефоны, личные ссылки/ники → `[скрыто]` (M-2).

    Применяется ко ВСЕМ материалам (не только студенческим): контакты в лекциях
    преподавателя тоже не должны попадать в RAG. ФИО преподавателей сохраняются —
    функция трогает только контакты и ссылки.
    """
    if not text:
        return ""
    return _mask_links_and_contacts(str(text))


def is_anonymous_material(tags: list[str] | None) -> bool:
    """Материал пришёл из студенческого архива (нужна очистка чанков)."""
    return ANONYMOUS_TAG in {str(tag) for tag in (tags or [])}


def _line_is_student_identity(line: str) -> bool:
    """Строка — подпись автора-студента, а не фраза «студенты выполняют…».

    Метка («Студент», «Выполнил», «Группа») уже совпала. Подписью считаем строку,
    где дальше есть шифр группы, ФИО/инициалы или разделитель (`:`/`-`).
    Иначе — это обычный текст лекции, его трогать нельзя.
    """
    without_label = _STUDENT_LABEL_RE.sub("", line, count=1)
    if not without_label.strip():
        return False
    if _GROUP_ANY_RE.search(line):
        return True
    if _PERSON_INITIALS_RE.search(without_label) or _PERSON_FULL_RE.search(without_label):
        return True
    # Разделитель сразу после метки («Студент: …», «Группа — …»), а не дефис
    # где-то в тексте: иначе строка «Студенты выполняют работу 1-3» гасится зря.
    return bool(re.match(r"\s*[:：\-–—]", without_label))


def _mask_links_and_contacts(text: str) -> str:
    """Ссылки на личные профили и контакты — вырезаются везде, в т.ч. у преподавателя."""
    text = _GIT_RE.sub(REDACTED, text)
    text = _TELEGRAM_RE.sub(REDACTED, text)
    text = _SOCIAL_RE.sub(REDACTED, text)
    text = _EMAIL_RE.sub(REDACTED, text)
    text = _PHONE_RE.sub(REDACTED, text)
    return _NICK_RE.sub(REDACTED, text)


def _is_surname_line(line: str) -> bool:
    """Строка целиком — фамилия (или «Фамилия И.О.») на титульнике/в подписи.

    Ловит случай, который пропускали остальные правила: отдельная строка
    «Довженко» без метки и инициалов (она попала в `document_chunks`, аудит P0-1).
    Заголовки документов («Введение», «Лабораторная работа») не трогаем —
    они в `_TITLE_KEEP_WORDS`.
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
    """ФИО/инициалы/фамилия после метки — только для строк БЕЗ метки преподавателя."""
    text = _PERSON_FULL_RE.sub(REDACTED, text)
    text = _PERSON_INITIALS_RE.sub(REDACTED, text)
    return _SURNAME_AFTER_LABEL_RE.sub(lambda match: match.group("lead") + REDACTED, text)


def _strict_pass(text: str) -> str:
    """Второй проход: строки с остаточными ПДн гасятся целиком (кроме преподавательских)."""
    result: list[str] = []
    for line in text.split("\n"):
        if _TEACHER_LINE_RE.match(line):
            # ФИО преподавателя сохраняем, шифры групп/контакты — маскируем.
            result.append(_GROUP_ANY_RE.sub(REDACTED, _mask_links_and_contacts(line)))
            continue
        result.append(REDACTED if any(pattern.search(line) for pattern in _PII_MARKERS) else line)
    return "\n".join(result)


def residual_pii(text: str) -> list[str]:
    """Категории оставшихся ПДн (без самих значений) — для WARNING в `worker`.

    Строки преподавателя (`Проверил: Петров П.П.`) не считаются утечкой: это
    официальные авторы, политика разрешает их упоминать.
    """
    if not text:
        return []
    categories = (
        ("email", _EMAIL_RE),
        ("phone", _PHONE_RE),
        ("telegram", _TELEGRAM_RE),
        ("nick", _NICK_RE),
        ("social", _SOCIAL_RE),
        ("git", _GIT_RE),
        ("group", _GROUP_ANY_RE),
        ("person", _PERSON_INITIALS_RE),
    )
    hits: list[str] = []
    for line in str(text).split("\n"):
        if _TEACHER_LINE_RE.match(line):
            # W0-01: ФИО преподавателя — не утечка, но шифр группы и контакты
            # на его строке («Профессор Иванов И.И. М8О-307Б») — утечка.
            for name, pattern in categories:
                if name != "person" and name not in hits and pattern.search(line):
                    hits.append(name)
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
    text = (line or "").strip().strip(";:,")
    if not text or len(text) > 60:
        return False
    tokens = [token for token in re.split(r"\s+", text) if token]
    if not 2 <= len(tokens) <= 4:
        return False
    if any(len(token) > 20 for token in tokens):
        return False
    initials = sum(1 for token in tokens if re.fullmatch(r"(?:[А-ЯЁA-Z]\.){1,3}", token))
    words = sum(1 for token in tokens if re.fullmatch(r"[А-ЯЁA-Z][а-яёa-z\-]+", token))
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


def sanitize_text(
    text: str,
    *,
    owner_login: str = "",
    repo_name: str = "",
    redact_student_names: bool = True,
    strict: bool = False,
) -> str:
    """Вырезает ПДн студентов из текста, сохраняя строки преподавателя.

    `strict=True` — второй, более жёсткий проход: любая строка с остаточными ПДн
    гасится целиком. Используется `worker`, если обычный проход не помог.
    """
    if not text:
        return ""

    lines = str(text).replace("\r\n", "\n").replace("\r", "\n").split("\n")
    cleaned: list[str] = []
    teacher_budget = 0
    for line in lines:
        if _TEACHER_LINE_RE.match(line):
            # Строку преподавателя сохраняем (контакты из неё всё равно вычистятся).
            # Если ФИО не в этой строке («Проверил:»), следующие 1-2 строки тоже его.
            teacher_budget = (
                0 if _PERSON_INITIALS_RE.search(line) or _PERSON_FULL_RE.search(line) else 2
            )
            # W0-01: шифр группы на строке преподавателя тоже не публикуем.
            cleaned.append(_GROUP_ANY_RE.sub(REDACTED, _mask_links_and_contacts(line)))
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
            # («ЛР4 6 Довженко», «# ЛР4 6 Довженко»), которая иначе попадала в RAG.
            masked = _strip_lone_surnames(masked)
        cleaned.append(masked)

    if redact_student_names:
        cleaned = _redact_names_after_labels(cleaned)

    result = _GROUP_ANY_RE.sub(REDACTED, "\n".join(cleaned))
    result = _mask_inline_student_signatures(result)
    result = _KNOWN_LEAKED_SURNAMES_RE.sub(REDACTED, result)
    if strict:
        result = _strict_pass(result)
    return _sub_identity(result, owner_login, repo_name)


# --- W0-01: мягкая очистка не-`anonymous-source` материалов (P0-09) -------------
#: Метка подписи студента для `sanitize_student_pii`. В отличие от
#: `_STUDENT_LABEL_RE` здесь нет `автор`/`группа`: «Автор: Петров П.П.» в
#: официальном пособии — легитимный автор, его не трогаем. Граница после метки —
#: «не буква», а не `\b`: строка «Студент____ гр. …» тоже ловится.
_STUDENT_SIGNATURE_RE = re.compile(
    _LINE_PREFIX
    + r"(?:(?:работу\s+)?выполнил(?:а|и)?"
    r"|студент(?:ка|ки|ы)?"
    r"|обучающ(?:ийся|аяся|иеся|егося|ейся)"
    r"|исполнитель"
    r"|ст\.?\s*гр(?:\.|уппы)"
    r"|студенческий\s+билет"
    r"|номер\s+студенческого\s+билета"
    r"|№\s*студ(?:енческого)?\.?\s*билета"
    r"|зач[её]тн(?:ая|ой)\s+книжк[аи]"
    r"|шифр(?:\s+группы)?)(?![А-Яа-яЁёA-Za-z])",
    re.IGNORECASE,
)
#: Остаток строки после метки — только «[студент] [гр./группы] Фамилия [И.О.]».
_SIGNATURE_TAIL_SURNAME_RE = re.compile(
    r"^\s*(?:(?:студент(?:ка)?|гр\.?|группы)\s*)*"
    r"[А-ЯЁ][а-яё\-]{2,20}(?:\s+[А-ЯЁ]\.(?:\s*[А-ЯЁ]\.)?)?\s*[.,;]?\s*$"
)
#: Номер студенческого билета / зачётной книжки внутри строки.
_STUDENT_ID_RE = re.compile(
    r"(?P<lead>(?:студенческ\w*\s+билет\w*|зач[её]тн\w*\s+книжк\w*|зач[её]тк\w*"
    r"|№\s*зач\.?\s*кн\.?)\s*(?:№|N|no\.?)?\s*[:#]?\s*)"
    r"(?P<num>[0-9A-ZА-ЯЁ][0-9A-ZА-ЯЁ\-/]{3,14})",
    re.IGNORECASE,
)
#: Короткий шифр группы при явном маркере: «гр. 409B», «группа 211Б-23».
_GROUP_SHORT_AFTER_GR_RE = re.compile(
    r"(?P<lead>(?<![А-Яа-яЁё])гр\.\s*(?:№\s*)?)"
    r"(?P<code>\d{3}[A-ZА-ЯЁa-zа-яё]{0,2}(?:[-–]\d{2})?)(?![0-9A-Za-zА-Яа-яЁё])",
    re.IGNORECASE,
)
_GROUP_SHORT_AFTER_WORD_RE = re.compile(
    r"(?P<lead>(?<![А-Яа-яЁё])групп\w*\s+(?:№\s*)?)"
    r"(?P<code>\d{3}[A-ZА-ЯЁa-zа-яё]{1,2}(?:[-–]\d{2})?)(?![0-9A-Za-zА-Яа-яЁё])",
    re.IGNORECASE,
)
_SURNAME_TOKEN = (
    r"[А-ЯЁ][а-яё\-]{2,20}(?:\s+[А-ЯЁ]\.(?:\s*[А-ЯЁ]\.)?)?"
    # «выполнили Лабораторную работу» — не фамилия: дальше строчное слово.
    r"(?![а-яё\-])(?!\s+[а-яё])"
)
#: Токен фамилии после явного маркера группы (`студент группы [скрыто] Сидоров и …`):
#: допускает строчное слово дальше по предложению, слово проверяется по `_TITLE_KEEP_WORDS`.
_GROUP_TAIL_NAME_TOKEN = (
    r"(?P<first>[А-ЯЁ][а-яё\-]{2,20})(?P<init>\s+[А-ЯЁ]\.(?:\s*[А-ЯЁ]\.)?)?(?![А-Яа-яЁё\-])"
)
#: «студентка группы [скрыто] Довженко А.» / «гр. [скрыто] Сидорова» — фамилия после шифра.
_STUDENT_GROUP_SURNAME_RE = re.compile(
    r"(?P<lead>(?:(?i:студент\w*)\s+)?(?i:гр\.|группы|группа)\s*\[скрыто\][\s,:;\-–—]*)"
    + _GROUP_TAIL_NAME_TOKEN
)
#: «выполнил(а) [студент(ка)] Иванов И.И.» внутри строки.
_DONE_BY_SURNAME_RE = re.compile(
    r"(?P<lead>(?i:выполнил[аи]?)\s*[:\-–—]?\s*(?:(?i:студент(?:ка)?)\s+)?)(?P<name>"
    + _SURNAME_TOKEN
    + r")"
)
#: «обучающийся: Иванов» внутри строки.
_LEARNER_SURNAME_RE = re.compile(
    r"(?P<lead>(?i:обучающ(?:ийся|аяся))\s*[:\-–—]?\s*)(?P<name>" + _SURNAME_TOKEN + r")"
)
#: «в таблице подписей … фамилии Иванов и Петров» (только при слове «подпис…»/«штамп…»).
_SIGNATURE_TABLE_NAMES_RE = re.compile(
    r"(?P<lead>(?i:фамили[яийюеямх]*)\s*:?\s*)"
    r"(?P<names>[А-ЯЁ][а-яё\-]{2,20}(?:\s+[А-ЯЁ]\.(?:\s*[А-ЯЁ]\.)?)?"
    r"(?:\s*(?:,|\bи\b)\s*[А-ЯЁ][а-яё\-]{2,20}(?:\s+[А-ЯЁ]\.(?:\s*[А-ЯЁ]\.)?)?)*)"
)
_SIGNATURE_CONTEXT_RE = re.compile(r"(?i)(?:подпис|штамп|основн\w+\s+надпис)")

#: Персональный журнал посещаемости/оценок — документ с ПДн, не учебный материал.
PERSONAL_JOURNAL_RE = re.compile(
    r"(?i)\b(?:журнал\w*\s+(?:групп[ыа]|посещаемост|успеваемост)"
    r"|отметк\w*\s+посещаемост"
    r"|ведомост[ьи]\s+(?:оценок|посещаемост|успеваемост))"
)


def is_personal_journal(*texts: str | None) -> bool:
    """В описании Vision/тексте — персональный журнал посещаемости/ведомость оценок."""
    return any(PERSONAL_JOURNAL_RE.search(str(value or "")) for value in texts)


def _student_signature_line(line: str) -> bool:
    """Строка — подпись студента («Выполнил: …», «Студент____ гр. …»), а не текст лекции."""
    match = _STUDENT_SIGNATURE_RE.match(line)
    if not match:
        return False
    tail = line[match.end() :]
    if not tail.strip():
        return False
    if _GROUP_ANY_RE.search(line) or _GROUP_SHORT_RE.search(tail):
        return True
    if _PERSON_INITIALS_RE.search(tail) or _PERSON_FULL_RE.search(tail):
        return True
    if re.match(r"\s*[:：\-–—_№]", tail):
        return True
    return bool(_SIGNATURE_TAIL_SURNAME_RE.match(tail))


def _mask_name_group(match: re.Match[str]) -> str:
    return match.group("lead") + REDACTED


def _mask_group_tail_name(match: re.Match[str]) -> str:
    first = match.group("first")
    if first.lower() in _TITLE_KEEP_WORDS and not match.group("init"):
        return match.group(0)
    return match.group("lead") + REDACTED


def _mask_inline_student_signatures(text: str) -> str:
    """Маскирует инлайн-конструкции авторства/подписей студента (идемпотентно)."""
    out_lines: list[str] = []
    for line in text.split("\n"):
        if _TEACHER_LINE_RE.match(line):
            out_lines.append(line)
            continue
        line = _STUDENT_GROUP_SURNAME_RE.sub(_mask_group_tail_name, line)
        line = _DONE_BY_SURNAME_RE.sub(_mask_name_group, line)
        line = _LEARNER_SURNAME_RE.sub(_mask_name_group, line)
        if _SIGNATURE_CONTEXT_RE.search(line):
            line = _SIGNATURE_TABLE_NAMES_RE.sub(lambda m: m.group("lead") + REDACTED, line)
        out_lines.append(line)
    return "\n".join(out_lines)


def sanitize_student_pii(text: str) -> str:
    """Мягкая очистка ПДн студентов для НЕ-`anonymous-source` (практики, методички, UGC-поля).

    Маскирует контакты, шифры групп МАИ (включая «гр. 409B»), номера студбилетов/
    зачёток и явные подписи студента («Выполнил(а): …», «Студент____ гр. …»,
    «студентка группы … Фамилия», «Обучающийся: …»). Строки преподавателя/
    проверяющего/рецензента сохраняются (на них маскируются только шифры групп и
    контакты). Агрессивные эвристики `_strip_lone_surnames`/`_is_surname_line` НЕ
    вызываются: фамилии учёных и авторов официальных пособий остаются.
    """
    if not text:
        return ""
    value = str(text).replace("\r\n", "\n").replace("\r", "\n")
    value = _mask_links_and_contacts(value)
    value = _STUDENT_ID_RE.sub(lambda m: m.group("lead") + REDACTED, value)

    lines = value.split("\n")
    cleaned: list[str] = []
    for line in lines:
        if _TEACHER_LINE_RE.match(line):
            cleaned.append(line)
            continue
        if _student_signature_line(line):
            cleaned.append(REDACTED)
            continue
        cleaned.append(line)
    cleaned = _redact_names_after_labels(cleaned)

    result = "\n".join(cleaned)
    result = _GROUP_ANY_RE.sub(REDACTED, result)
    result = _GROUP_SHORT_AFTER_GR_RE.sub(lambda m: m.group("lead") + REDACTED, result)
    result = _GROUP_SHORT_AFTER_WORD_RE.sub(lambda m: m.group("lead") + REDACTED, result)

    result = _mask_inline_student_signatures(result)
    return _KNOWN_LEAKED_SURNAMES_RE.sub(REDACTED, result)


_ANY_URL_RE = re.compile(r"(?:https?://|www\.)\S+", re.IGNORECASE)

#: Распознавание типа по имени/заголовку: `ЛР3_Иванов` → «Лабораторная_работа».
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
#: «ЛР4 6», «лр №7» → канонический заголовок без фамилии.
_LAB_TITLE_RE = re.compile(r"^\s*лр\s*[№\-–—]?\s*(\d{1,3})(?!\d)", re.IGNORECASE)
_LECTURE_TITLE_RE = re.compile(r"^\s*лекц\w*\s*[№\-–—]?\s*(\d{1,3})(?!\d)", re.IGNORECASE)


def _strip_lone_surnames(text: str) -> str:
    """Убирает одиночные фамилии из заголовка/имени файла.

    «ЛР4 6 Довженко» → «ЛР4 6»; «Лабораторная работа 3» не меняется. Слово
    сохраняется, если оно из `_TITLE_KEEP_WORDS` или стоит перед строчным словом
    («Курсовая работа по Фундаментальной информатике» — это прилагательное).
    """

    def _keep(match: re.Match[str]) -> str:
        word = match.group(0)
        return word if word.lower() in _TITLE_KEEP_WORDS else " "

    return re.sub(
        r"(?<![\wА-Яа-яЁё\-])[А-ЯЁ][а-яё\-]{2,19}(?![\wА-Яа-яЁё\-])(?!\s+[а-яё])",
        _keep,
        text,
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


def _strip_latin_surnames(text: str) -> str:
    """Убирает латинские фамилии студентов из заголовка/имени файла.

    «LR5 Esmedlyaev» → «LR5 »; «Python для инженеров» не меняется (слова из
    `_LATIN_TITLE_KEEP_WORDS` сохраняются).
    """

    def _keep(match: re.Match[str]) -> str:
        word = match.group(0)
        return word if word.lower() in _LATIN_TITLE_KEEP_WORDS else " "

    return re.sub(
        r"(?<![A-Za-zА-Яа-яЁё0-9_])[A-Z][a-z'\-]{3,24}(?![A-Za-zА-Яа-яЁё0-9_])",
        _keep,
        text,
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
    value = str(title or "")
    value = _ANY_URL_RE.sub(" ", value)
    value = _mask_links_and_contacts(value)
    value = _GROUP_ANY_RE.sub(" ", value)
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
    raw = str(name or "").replace("\\", "/").rsplit("/", 1)[-1].strip()
    stem = raw
    extension = ""
    if "." in raw:
        stem, tail = raw.rsplit(".", 1)
        cleaned_tail = re.sub(r"[^A-Za-z0-9]", "", tail).lower()
        extension = f".{cleaned_tail}" if cleaned_tail else ""

    stem = _ANY_URL_RE.sub(" ", stem)
    stem = _mask_links_and_contacts(stem)
    stem = _GROUP_ANY_RE.sub(" ", stem)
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


def neutral_anonymous_filename(material_id: int, extension: str | None = None) -> str:
    """Нейтральное имя для HTTP-заголовка скачивания анонимного материала."""
    ext = re.sub(r"[^A-Za-z0-9]", "", str(extension or "")).lower()
    return f"material_{int(material_id)}.{ext or 'bin'}"


__all__ = [
    "ANONYMOUS_TAG",
    "INTERNAL_TAGS",
    "PERSONAL_JOURNAL_RE",
    "PLACEHOLDER_VALUES",
    "REDACTED",
    "clean_placeholder",
    "contains_pii",
    "is_anonymous_material",
    "is_personal_journal",
    "mask_contacts",
    "neutral_anonymous_filename",
    "public_tags",
    "residual_pii",
    "sanitize_filename",
    "sanitize_student_pii",
    "sanitize_text",
    "sanitize_title",
]
