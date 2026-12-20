"""Единое stdlib-ядро обезличивания и защиты ПДн (Фаза 6/14/23, W0-01, W1-01a).

Объединяет чистые функции из:
* `backend/app/services/privacy.py` (включая все фиксы `W0-01`);
* `scraper/scraper/privacy.py` (`fix_mojibake`, `extract_institute_number`,
  `institute_from_department`, `neutral_description`, `has_useful_text`,
  `is_anonymous_source`);
* `scraper/scraper/pii_sanitizer.py` (`OFFICIAL_DOMAINS`, `CODE_AT_TOKENS`,
  `SQL_CONTACT_PATTERN`, `mask_public_contacts`, `has_public_contacts`,
  `sanitize_public_fields`).

Двухуровневая защита фамилий учёных (`P1-24`):
* Уровень 1 (`_SCIENTIST_EPONYM_FORMS`): однозначные STEM-фамилии учёных
  (единственное число падежных форм + дефисные эпонимы + частицы `фон`/`де`);
* Уровень 2 (`_AMBIGUOUS_SCIENTIST_FORMS`): короткие/омонимичные фамилии
  (`Ом`, `Бор`, `Грин`, `Стокс`, `Марков`, `Морган`, `Ферма`, `Вин`, `Холл`,
  `Гук`, `Мах`, `Фруд`, `Мур`, `Пост`, `Хип`, `Пратт`, `Ахо`, `Чёрч`, `Вальд`,
  `Симпсон`, `Нейман`, `Бойль`, `Шарль`, `Форд`, `Прим`, `Кнут`, `Био`) —
  сохраняются ТОЛЬКО при наличии родового научного термина в окне ±3 токена.

Жёсткий приоритет ПДн: оба уровня whitelist отключаются при наличии
студенческого контекста (`студент*`, `выполнил*`, `групп*`, `гр.`, `подпис*`,
`фамили*`, `студбилет*`, `зачетк*`, `ведомост*`, `журнал посещаемост*`),
инициалов/ФИО (кроме строк преподавателя) или совпадении с
`_KNOWN_LEAKED_SURNAMES_RE`.

Чистый stdlib (`re`, `typing`).
"""
from __future__ import annotations

import re
from typing import Any

#: Технический тег материала из студенческого архива. В UI/API не показывается.
ANONYMOUS_TAG = "anonymous-source"
#: Служебные теги, которые не должны попадать в публичные ответы API.
INTERNAL_TAGS = frozenset({ANONYMOUS_TAG})

#: Флаг источника в `config_json`: включать строгую анонимизацию.
ANONYMIZE_FLAG = "anonymize_student_content"
#: Нейтральное публичное описание материала из студенческого источника.
NEUTRAL_STUDENT_DESCRIPTION = "Открытый студенческий архив МАИ"
#: Минимум полезного текста после очистки.
MIN_USEFUL_TEXT_CHARS = 300

REDACTED = "[скрыто]"
PHONE_PLACEHOLDER = "[телефон скрыт]"
CONTACT_PLACEHOLDER = "[контакт скрыт]"

#: Официальные домены МАИ: их почта и ссылки сохраняются в режиме `strict=False`.
OFFICIAL_DOMAINS: tuple[str, ...] = (
    "mai.ru",
    "institutes.mai.ru",
    "files.mai.ru",
    "mai904.ru",
    "strela.mai.ru",
)

#: Служебные `@`-токены кода/Doxygen/линкера — это НЕ Telegram-ники.
CODE_AT_TOKENS: frozenset[str] = frozenset(
    {
        "plt", "got", "gotplt", "glibc", "param", "return", "brief", "note", "see",
        "author", "date", "version", "file", "class", "struct", "enum", "typedef",
        "define", "include", "warning", "deprecated", "throws", "exception", "code",
        "endcode", "mainpage", "page", "section", "subsection", "ref", "anchor",
        "link", "endlink", "copydoc", "overload", "pure", "virtual", "property",
        "interface", "protocol", "namespace", "package", "private", "public",
        "protected", "static", "final", "abstract", "synthesize", "selector",
        "encode", "import", "implementation", "end", "autoreleasepool", "try",
        "catch", "finally", "throw", "synchronized", "available", "dynamic",
        "optional", "required", "compatibility_alias", "defs", "objc", "superclass",
        "vitos", "karma", "mbp", "entry", "macbook", "mail",
    }
)

#: Регэксп для SQL-отбора кандидатов (`~*`).
SQL_CONTACT_PATTERN = (
    r"(@[A-Za-z0-9_]{3,}|t\.me/|vk\.com/"
    r"|[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}|\+7[ (]?\d{3})"
)

#: Признаки mojibake: UTF-8 байты кириллицы, прочитанные как cp1251/cp866 (`╨┤╨╗╤П`).
_MOJIBAKE_MARKERS = ("╨", "╤", "╬", "╧", "╪", "╫")


def _decode_mojibake_token(token: str) -> str | None:
    for encoding in ("cp866", "cp1251", "cp437"):
        try:
            return token.encode(encoding).decode("utf-8")
        except (UnicodeEncodeError, UnicodeDecodeError):
            continue
    return None


def fix_mojibake(text: str | None) -> str:
    """Восстанавливает кириллицу из cp866/cp1251/cp437-mojibake (`╨Т╨╗╨░╨┤` → `Влад`)."""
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
    parts = re.split(r"(\s+)", value)
    for index, part in enumerate(parts):
        if not part or part.isspace() or not any(m in part for m in _MOJIBAKE_MARKERS):
            continue
        repaired = _decode_mojibake_token(part)
        if repaired:
            parts[index] = repaired
    return "".join(parts)


# --- Контакты, ссылки и шифры групп --------------------------------------------

_EMAIL_RE = re.compile(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}")
_PHONE_RE = re.compile(
    r"(?<!\d)(?:\+7|8)[\s\-().]*\d{3}[\s\-().]*\d{3}[\s\-]*\d{2}[\s\-]*\d{2}(?!\d)"
)
_TELEGRAM_RE = re.compile(
    r"(?:https?://)?(?:www\.)?(?:t\.me|telegram\.me)/[A-Za-z0-9_+\-]+", re.IGNORECASE
)
_NICK_RE = re.compile(r"(?<![\w@])@[A-Za-z0-9_]{4,32}\b")
_PUBLIC_NICK_RE = re.compile(r"(?<![\w@.])@([A-Za-z][A-Za-z0-9_]{3,31})(?![\w])")
_SOCIAL_RE = re.compile(
    r"(?:https?://)?(?:www\.|m\.)?(?:vk\.com|vk\.ru|ok\.ru|instagram\.com|tiktok\.com"
    r"|facebook\.com|youtu\.be|youtube\.com/(?:@|channel/|user/))/[^\s)\]\"'<>]*",
    re.IGNORECASE,
)
_PUBLIC_SOCIAL_RE = re.compile(
    r"(?:https?://)?(?:www\.|m\.)?"
    r"(?:vk\.com|vk\.ru|ok\.ru|instagram\.com|tiktok\.com|facebook\.com)"
    r"/[^\s)\]\"'<>]*",
    re.IGNORECASE,
)
_GIT_RE = re.compile(
    r"(?:https?://)?(?:www\.)?(?:github\.com|gitlab\.com|bitbucket\.org"
    r"|raw\.githubusercontent\.com|codeload\.github\.com|habr\.com/users)/[^\s)\]\"'<>]*",
    re.IGNORECASE,
)
_ANY_URL_RE = re.compile(r"(?:https?://|www\.)[^\s)\]\"'<>]+", re.IGNORECASE)

#: Номер института из шифра группы: «М8О-211Б-23» → 8.
_GROUP_INSTITUTE_RE = re.compile(
    r"(?<![А-Яа-яЁёA-Za-z0-9])[МM]\s*(\d{1,2})\s*[ОOо0](?![\d])"
)
#: Код кафедры: «Кафедра 402», «каф. 610», «кафедры № 902».
_DEPARTMENT_RE = re.compile(r"(?:кафедр[аы]|каф\.)\s*№?\s*(\d{3,4})", re.IGNORECASE)

#: Шифры учебных групп МАИ (W0-01: целиком, без хвостов вида `В-25`/`.БВ-25`).
_GROUP_VARIANT_A = (
    r"(?:[МMТT]\s*(?:1[0-24]|[1-9])|(?:1[0-24]|[1-9])\s*[МM])\s*[ОOо0ВBвЗ3]\s*[-–—]\s*"
    r"\d{2,3}(?:\.\d{1,2})?(?:\.?[А-ЯЁA-Zа-яё]{1,4}(?![А-ЯЁA-Zа-яё]))?"
    r"(?:\s*[-–—]\s*\d{2,4}(?!\d))?"
)
_GROUP_VARIANT_B = (
    r"(?:1[0-24]|[1-9])\s*[ОOВB]\s*[-–—]\s*\d{3}\.?[А-ЯЁA-Zа-яё]{1,4}(?![А-ЯЁA-Zа-яёa-z])"
    r"(?:\s*[-–—]\s*\d{2,4}(?!\d))?"
)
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
#: Короткий шифр в заголовке (`409B`, `211Б-23`): не трогает `220В`, `380V`, `100К`.
_GROUP_SHORT_TITLE_RE = re.compile(
    r"(?<![0-9A-Za-zА-Яа-яЁё])\d{3}(?:[A-ZА-ЯЁ]{1,2}[-–—]\d{2}|[ABБВСМТ])(?![0-9A-Za-zА-Яа-яЁё])"
)
#: Короткий шифр с годом в обычном тексте (`211Б-23`, `307С-18`) — безопасен для `220В`/`380V`/`100К`.
_GROUP_SHORT_WITH_YEAR_RE = re.compile(
    r"(?<![0-9A-Za-zА-Яа-яЁё])\d{3}[A-ZА-ЯЁa-zа-яё]{1,2}[-–—]\d{2}(?![0-9A-Za-zА-Яа-яЁё])"
)
#: Короткий шифр группы при явном маркере: «гр. 409B», «группа 211Б-23».
_GROUP_SHORT_AFTER_GR_RE = re.compile(
    r"(?P<lead>(?<![А-Яа-яЁё])гр\.\s*(?:№\s*)?)"
    r"(?P<code>\d{3}[A-ZА-ЯЁa-zа-яё]{0,2}(?:[-–—]\d{2})?)(?![0-9A-Za-zА-Яа-яЁё])",
    re.IGNORECASE,
)
_GROUP_SHORT_AFTER_WORD_RE = re.compile(
    r"(?P<lead>(?<![А-Яа-яЁё])групп\w*\s+(?:№\s*)?)"
    r"(?P<code>\d{3}[A-ZА-ЯЁa-zа-яё]{1,2}(?:[-–—]\d{2})?)(?![0-9A-Za-zА-Яа-яЁё])",
    re.IGNORECASE,
)
#: Проверка короткого шифра для `residual_pii` / `_strict_pass`.
_GROUP_SHORT_DETECT_RE = re.compile(
    r"(?:"
    r"(?<![0-9A-Za-zА-Яа-яЁё])\d{3}[A-ZА-ЯЁa-zа-яё]{1,2}[-–—]\d{2}(?![0-9A-Za-zА-Яа-яЁё])"
    r"|(?<![А-Яа-яЁё])гр\.\s*(?:№\s*)?\d{3}[A-ZА-ЯЁa-zа-яё]{0,2}(?:[-–—]\d{2})?(?![0-9A-Za-zА-Яа-яЁё])"
    r"|(?<![А-Яа-яЁё])групп\w*\s+(?:№\s*)?\d{3}[A-ZА-ЯЁa-zа-яё]{1,2}(?:[-–—]\d{2})?(?![0-9A-Za-zА-Яа-яЁё])"
    r")",
    re.IGNORECASE,
)
#: Номер студенческого билета / зачётной книжки.
_STUDENT_ID_RE = re.compile(
    r"(?P<lead>(?:студ(?:енческ\w*)?\.?\s*билет\w*|студбилет\w*|зач[её]тн\w*\s+книжк\w*|зач[её]тк\w*"
    r"|№\s*зач\.?\s*кн\.?|билет\s+студент\w*)\s*(?:№|N|no\.?)?\s*[:#]?\s*)"
    r"(?P<num>[0-9A-ZА-ЯЁ][0-9A-ZА-ЯЁ\-/]{3,14})",
    re.IGNORECASE,
)
_STUDENT_TICKET_PUBLIC_RE = re.compile(
    r"(?:студ(?:енческ\w*)?\.?\s*билет\w*|билет\s*студент\w*|№\s*студ\w*)"
    r"\s*[:№#]?\s*\d{5,8}",
    re.IGNORECASE,
)

# --- Метки и ФИО ---------------------------------------------------------------

_LINE_PREFIX = r"^[ \t]*(?:(?:/{2,}|\*|/\*+|#|\d{1,3}\s*[.)*])\s*)*"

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
    r"|студ\.?\s*билет"
    r"|номер\s+студенческого\s+билета"
    r"|№\s*студ(?:енческого)?\.?\s*билета"
    r"|шифр(?:\s+группы)?)\b",
    re.IGNORECASE,
)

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
_SURNAME_AFTER_LABEL_RE = re.compile(
    r"(?P<lead>(?i:гр\.|группы|группа|студент(?:ка|ки|ы)?|выполнил(?:а|и)?"
    r"|автор(?:ы)?)[\s.:,\-–—]*)"
    r"(?P<name>[А-ЯЁ][а-яё\-]{2,20}(?:\s+[А-ЯЁ]\.(?:\s*[А-ЯЁ]\.)?)?)"
)

#: Подтверждённые аудитом 11.12.2026 и W0-01 утёкшие студенческие фамилии.
_KNOWN_LEAKED_SURNAMES_RE = re.compile(
    r"(?<![A-Za-zА-Яа-яЁё])(?:клименко|довженко|рыбоненко|рябинин[аоуы]?|мазурин[аойуы]?)(?![A-Za-zА-Яа-яЁё])",
    re.IGNORECASE,
)

#: Контекст студента/подписи: отключает ОБА уровня whitelist учёных (жёсткий приоритет ПДн).
_STUDENT_CONTEXT_RE = re.compile(
    r"(?i)(?:студент\w*|обучающ\w*|выполнил\w*|исполнител\w*\s*(?:[:\-–—]|[А-ЯЁ][а-яё])|подпис\w*"
    r"|фамили\w*|групп\w*|(?<![а-яёa-z])гр\.|студ\.?\s*билет\w*|студбилет\w*"
    r"|зач[её]тк\w*|зач[её]тн\w*\s+книжк\w*|ведомост\w*|журнал\w*\s+посещаемост\w*)"
)

_PII_MARKERS = (
    _EMAIL_RE,
    _PHONE_RE,
    _TELEGRAM_RE,
    _NICK_RE,
    _SOCIAL_RE,
    _GIT_RE,
    _GROUP_ANY_RE,
    _GROUP_SHORT_DETECT_RE,
    _STUDENT_ID_RE,
    _PERSON_INITIALS_RE,
)

# --- Двухуровневый whitelist фамилий учёных (P1-24) ----------------------------


def _norm_ru(token: str) -> str:
    return token.lower().replace("ё", "е")


def _decline_ru_surname(base: str, kind: str) -> set[str]:
    """Детерминированный генератор русских падежных форм (только ед. ч.)."""
    norm = _norm_ru(base)
    if kind == "inv":
        return {norm}
    if kind == "adj":
        stem = norm[:-2]
        return {stem + end for end in ("ий", "ой", "ого", "ому", "им", "ым", "ом")}
    if kind == "poss":
        return {norm + end for end in ("", "а", "у", "ым", "ом", "е")}
    if kind == "iy":
        stem = norm[:-2]
        return {stem + end for end in ("ий", "ия", "ию", "ием", "ии")}
    if kind == "ey":
        stem = norm[:-1]
        return {stem + end for end in ("й", "я", "ю", "ем", "е")}
    if kind == "soft":
        stem = norm[:-1]
        return {stem + end for end in ("ь", "я", "ю", "ем", "е")}
    if kind == "fem":
        stem = norm[:-1]
        if norm.endswith("я"):
            return {stem + end for end in ("я", "и", "е", "ю", "ей")}
        return {stem + end for end in ("а", "ы", "е", "у", "ой")}
    return {norm + end for end in ("", "а", "у", "ом", "ем", "е")}


def _build_forms(spec: tuple[tuple[str, str], ...]) -> frozenset[str]:
    forms: set[str] = set()
    for surname, kind in spec:
        forms.update(_decline_ru_surname(surname, kind))
    return frozenset(forms)


#: Уровень 1: однозначные STEM-фамилии учёных и эпонимы (без ПДн-контекста и инициалов).
_SCIENTIST_EPONYM_SPEC: tuple[tuple[str, str], ...] = (
    # Математика
    ("гаусс", "cons"), ("эйлер", "cons"), ("дирихле", "inv"), ("тейлор", "cons"),
    ("маклорен", "cons"), ("фурье", "inv"), ("лагранж", "cons"), ("коши", "inv"),
    ("лаплас", "cons"), ("пуассон", "cons"), ("чебышев", "poss"), ("ляпунов", "poss"),
    ("бернулли", "inv"), ("остроградский", "adj"), ("крамер", "cons"), ("гамильтон", "cons"),
    ("якоби", "inv"), ("гессе", "inv"), ("вейерштрасс", "cons"), ("риман", "cons"),
    ("лебег", "cons"), ("гильберт", "cons"), ("банах", "cons"), ("колмогоров", "poss"),
    ("хинчин", "poss"), ("байес", "cons"), ("евклид", "cons"), ("пифагор", "cons"),
    ("архимед", "cons"), ("лейбниц", "cons"), ("лопиталь", "soft"), ("клеро", "inv"),
    ("абель", "soft"), ("куратовский", "adj"), ("галуа", "inv"), ("фибоначчи", "inv"),
    ("паскаль", "soft"), ("кантор", "cons"), ("кардано", "inv"), ("даламбер", "cons"),
    ("лиувилль", "soft"), ("гурвиц", "cons"), ("жордан", "cons"), ("кронекер", "cons"),
    ("эрмит", "cons"), ("лежандр", "cons"), ("бессель", "soft"), ("фредгольм", "cons"),
    ("вольтерра", "fem"), ("сильвестр", "cons"), ("пфафф", "cons"), ("риккати", "inv"),
    ("рунге", "inv"), ("кутта", "fem"), ("галеркин", "poss"), ("котельников", "poss"),
    ("гедель", "soft"), ("клини", "inv"), ("канторович", "cons"), ("левенштейн", "cons"),
    ("махаланобис", "cons"), ("пуанкаре", "inv"), ("дарбу", "inv"), ("фано", "inv"),
    ("ламе", "inv"), ("понтрягин", "poss"), ("капелли", "inv"), ("венн", "cons"),
    ("муавр", "cons"),
    # Физика, химия, механика
    ("ньютон", "cons"), ("максвелл", "cons"), ("лоренц", "cons"), ("лорентц", "cons"),
    ("кирхгоф", "cons"), ("кирхгофф", "cons"), ("больцман", "cons"), ("гейзенберг", "cons"),
    ("шредингер", "cons"), ("карно", "inv"), ("фарадей", "ey"), ("ампер", "cons"),
    ("кулон", "cons"), ("джоуль", "soft"), ("ленц", "cons"), ("савар", "cons"),
    ("планк", "cons"), ("паули", "inv"), ("ферми", "inv"), ("дирак", "cons"),
    ("бозе", "inv"), ("эйнштейн", "cons"), ("эрстед", "cons"), ("комптон", "cons"),
    ("доплер", "cons"), ("допплер", "cons"), ("френель", "soft"), ("гюйгенс", "cons"),
    ("снеллиус", "cons"), ("юнг", "cons"), ("брюстер", "cons"), ("мальюс", "cons"),
    ("малюс", "cons"), ("стефан", "cons"), ("клапейрон", "cons"), ("менделеев", "poss"),
    ("авогадро", "inv"), ("мариотт", "cons"), ("резерфорд", "cons"), ("кельвин", "cons"),
    ("фаренгейт", "cons"), ("цельсий", "iy"), ("тесла", "fem"), ("вебер", "cons"),
    ("генри", "inv"), ("сименс", "cons"), ("ватт", "cons"), ("герц", "cons"),
    ("кюри", "inv"), ("зеебек", "cons"), ("пельтье", "inv"), ("жуковский", "adj"),
    ("чаплыгин", "poss"), ("циолковский", "adj"), ("прандтль", "soft"), ("рейнольдс", "cons"),
    ("навье", "inv"), ("нуссельт", "cons"), ("кориолис", "cons"), ("клаузиус", "cons"),
    ("гиббс", "cons"), ("гельмгольц", "cons"), ("умов", "poss"),
    # CS, алгоритмы, теория информации, статистика
    ("шеннон", "cons"), ("хэмминг", "cons"), ("хемминг", "cons"), ("дейкстра", "fem"),
    ("беллман", "cons"), ("белман", "cons"), ("флойд", "cons"), ("уоршелл", "cons"),
    ("крускал", "cons"), ("краскал", "cons"), ("тьюринг", "cons"), ("хомский", "adj"), ("буль", "soft"),
    ("найквист", "cons"), ("кодд", "cons"), ("ривест", "cons"), ("шамир", "cons"),
    ("адлеман", "cons"), ("карп", "cons"), ("рабин", "poss"), ("хаффман", "cons"),
    ("хафман", "cons"), ("эдмондс", "cons"), ("тарьян", "cons"), ("штрассен", "cons"),
    ("карацуба", "fem"), ("пирсон", "cons"), ("спирмен", "cons"), ("фишер", "cons"),
    ("стьюдент", "cons"),
    # Вторые/редкие части составных эпонимов
    ("бойер", "cons"), ("корасик", "cons"), ("люссак", "cons"), ("диффи", "inv"),
    ("хеллман", "cons"), ("бройль", "soft"), ("моррис", "cons"),
)

_SCIENTIST_EPONYM_FORMS: frozenset[str] = _build_forms(_SCIENTIST_EPONYM_SPEC)

#: Уровень 2: короткие/омонимичные фамилии учёных (только рядом с родовым научным термином).
_AMBIGUOUS_SCIENTIST_SPEC: tuple[tuple[str, str], ...] = (
    ("ом", "cons"), ("бор", "cons"), ("грин", "cons"), ("стокс", "cons"),
    ("био", "inv"), ("форд", "cons"), ("прим", "cons"), ("кнут", "cons"),
    ("марков", "poss"), ("морган", "cons"), ("ферма", "inv"), ("вин", "cons"),
    ("холл", "cons"), ("гук", "cons"), ("мах", "cons"), ("фруд", "cons"),
    ("мур", "cons"), ("пост", "cons"), ("хип", "cons"), ("пратт", "cons"),
    ("ахо", "inv"), ("черч", "cons"), ("вальд", "cons"), ("симпсон", "cons"),
    ("нейман", "cons"), ("бойль", "soft"), ("шарль", "soft"), ("гей", "ey"),
    ("фик", "cons"), ("грам", "cons"), ("баше", "inv"),
)

_AMBIGUOUS_SCIENTIST_FORMS: frozenset[str] = _build_forms(_AMBIGUOUS_SCIENTIST_SPEC)

#: Дефисные эпонимы: пары основ (сверяются после `_norm_ru`).
_HYPHEN_EPONYMS: tuple[tuple[str, str], ...] = (
    ("остроградский", "гаусс"),
    ("био", "савар"),
    ("рунге", "кутта"),
    ("навье", "стокс"),
    ("бойер", "мур"),
    ("ахо", "корасик"),
    ("бойль", "мариотт"),
    ("гей", "люссак"),
    ("диффи", "хеллман"),
    ("беллман", "форд"),
    ("флойд", "уоршелл"),
    ("кнут", "моррис"),
    ("моррис", "пратт"),
    ("понтрягин", "куратовский"),
    ("кронекер", "капелли"),
    ("эйлер", "венн"),
)

_HYPHEN_EPONYM_FORMS: frozenset[str] = frozenset(
    f"{left}-{right_form}"
    for left_base, right_base in _HYPHEN_EPONYMS
    for left in (
        [_norm_ru(left_base)]
        + [
            f
            for f in (
                _SCIENTIST_EPONYM_FORMS | _AMBIGUOUS_SCIENTIST_FORMS
            )
            if f.startswith(_norm_ru(left_base)[: max(3, len(_norm_ru(left_base)) - 2)])
            and abs(len(f) - len(_norm_ru(left_base))) <= 3
        ]
    )
    for right_form in (
        [_norm_ru(right_base)]
        + [
            f
            for f in (
                _SCIENTIST_EPONYM_FORMS | _AMBIGUOUS_SCIENTIST_FORMS
            )
            if f.startswith(_norm_ru(right_base)[: max(3, len(_norm_ru(right_base)) - 2)])
            and abs(len(f) - len(_norm_ru(right_base))) <= 3
        ]
    )
)

#: Родовые научные термины (контекстное окно ±3 токена для уровня 2).
_SCIENCE_HEAD_RE = re.compile(
    r"^(?:теорем[а-я]*|метод[а-я]*|закон[а-я]*|формул[а-я]*|уравнени[а-я]*"
    r"|критери[а-я]*|преобразовани[а-я]*|интеграл[а-я]*"
    r"|ряд(?:а|у|ом|е|ы|ов|ам|ами|ах)?"
    r"|алгоритм[а-я]*|правил[а-я]*|лемм[а-я]*|неравенств[а-я]*|матриц[а-я]*"
    r"|распределени[а-я]*|схем[а-я]*|цикл[а-я]*|числ[а-я]*|постоянн[а-я]*"
    r"|эффект[а-я]*|принцип[а-я]*|пространств[а-я]*|оператор[а-я]*|тождеств[а-я]*"
    r"|полином[а-я]*|функци[а-я]*|сил(?:а|ы|е|у|ой|ою|ам|ами|ах)?"
    r"|опыт[а-я]*|признак[а-я]*|поток[а-я]*|теори[а-я]*|задач[а-я]*|модел[а-я]*"
    r"|аксиом[а-я]*|гипотез[а-я]*|атом[а-я]*|парадокс[а-я]*|фильтр[а-я]*"
    r"|цеп[а-я]*|граф(?:а|у|ом|е|ы|ов|ам|ами|ах)?|диаграмм[а-я]*|крив[а-я]*"
    r"|поверхност[а-я]*|многочлен[а-я]*|разложени[а-я]*|маятник[а-я]*"
    r"|коэффициент[а-я]*|тензор[а-я]*|постулат[а-я]*|услови[а-я]*|автомат[а-я]*"
    r"|машин[а-я]*|тезис[а-я]*|архитектур[а-я]*|процесс[а-я]*|смещени[а-я]*"
    r"|конус[а-я]*|игр[а-я]*)$"
)

#: Союзы/предлоги, которые НЕ должны «спасать» студенческую фамилию в `_strip_lone_surnames`.
_NON_SAVING_NEXT_WORDS = frozenset({"и", "или", "а", "но", "с", "к", "от", "на", "по"})

#: Слова-«не-фамилии» и базовые названия дисциплин/разделов (нормализованы с `е`).
_TITLE_KEEP_WORDS = frozenset(
    {
        "лабораторная", "лабораторные", "лабораторный", "лабораторных", "лекции",
        "лекция", "конспект", "конспекты", "курсовая", "курсовой", "курсовые",
        "отчет", "отчеты", "реферат", "контрольная", "домашняя", "задание",
        "работа", "работы", "пособие", "пособия", "учебник", "методичка",
        "методические", "методическое", "методических", "указания", "семинар",
        "практика", "практикум", "тесты", "билеты", "экзамен", "вариант", "часть",
        "том", "тема", "программа", "журнал", "сборник", "задачи", "решения",
        "ответы", "шпаргалка", "типовой", "расчет", "итоговый", "введение",
        "основы", "теория", "практические", "самостоятельная", "содержание",
        "учебный", "учебные", "учебное", "материал", "материалы", "практическая",
        "экзаменационные", "домашнее", "задания", "лекций", "семинары", "книга",
        "альбом", "плакаты", "схемы", "рисунки", "курс", "курса", "раздел", "глава",
        "приложение", "приложения", "зачет", "сессия", "контрольные",
        "фото", "скан", "сканы", "фотоматериал", "фотоматериалы", "страница",
        "страницы", "стр",
        "заключение", "оглавление", "литература", "аннотация", "таблица", "рисунок",
        "формула", "выводы", "список", "цель", "москва", "институт", "кафедра",
        "группа", "примеры", "данные", "метод", "методы", "итого", "всего",
        "дано", "найти", "решение", "ответ", "вывод", "ход", "приборы", "установка",
        "схема", "результаты", "расчеты", "обработка", "погрешность", "наблюдения",
        "измерения", "вопросы", "предмет", "документ", "общее", "лаборатория",
        "студент", "студенты", "студента", "студентка", "студентки", "группы", "групп",
        "закон", "законы", "ряд", "ряды", "теорема", "теоремы", "сила", "силы",
        "интеграл", "интегралы", "преобразование", "преобразования", "уравнение",
        "уравнения", "опыт", "опыты", "признак", "признаки", "алгоритм", "протокол",
        "волны", "архитектура", "правило", "правила", "критерий", "принцип",
        "эффект", "схема", "цикл", "число", "числа", "цепь", "цепи", "поток",
        "функция", "полином", "оператор", "тождество", "лемма", "аксиома",
        # Базовые названия дисциплин и разделов (P1-24).
        "электродинамика", "электростатика", "электромагнетизм", "термодинамика",
        "оптика", "кинематика", "динамика", "статика", "механика", "аэродинамика",
        "гидродинамика", "баллистика", "сопромат", "метрология", "стандартизация",
        "электротехника", "схемотехника", "электроника", "информатика",
        "программирование", "математика", "алгебра", "геометрия", "анализ",
        "топология", "статистика", "экономика", "правоведение", "философия",
        "история", "физика", "химия", "металловедение", "материаловедение",
        # Частые физико-математические существительные в начале коротких строк/заголовков.
        "напряжение", "ток", "сопротивление", "мощность", "частота", "температура",
        "давление", "резистор", "конденсатор", "индуктивность", "трансформатор",
        "диод", "транзистор", "масса", "скорость", "ускорение", "энергия", "заряд",
        "поле", "вектор", "матрица", "производная", "предел", "система", "график",
        "модуль", "сумма", "разность", "длина", "площадь", "объем", "время",
        "радиус", "диаметр", "угол", "высота", "ширина",
        # Общие учебные слова в заголовках (`История России`, `Деталь Е`, `Структуры.`).
        "россия", "россии", "русь", "руси", "деталь", "детали", "структуры", "виды",
        "подготовка", "конструирование", "крышка", "разрезы", "сечения", "эпюр", "эпюры",
    }
)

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

_PARTICLE_SURNAME_PAIRS: tuple[tuple[str, frozenset[str]], ...] = (
    ("фон", _decline_ru_surname("нейман", "cons")),
    ("де", _decline_ru_surname("бройль", "soft") | _decline_ru_surname("морган", "cons")),
)

_TOKEN_SPAN_RE = re.compile(r"[A-Za-zА-Яа-яЁё0-9]+(?:-[A-Za-zА-Яа-яЁё0-9]+)*")


def _is_hyphen_eponym(norm_word: str) -> bool:
    if "-" not in norm_word:
        return False
    if norm_word in _HYPHEN_EPONYM_FORMS:
        return True
    parts = norm_word.split("-")
    if len(parts) < 2:
        return False
    return all(part in _SCIENTIST_EPONYM_FORMS or part in _AMBIGUOUS_SCIENTIST_FORMS for part in parts)


def _has_science_head_nearby(tokens: list[tuple[str, int, int]], index: int, window: int = 3) -> bool:
    """Есть ли родовой научный термин в окне ±`window` токенов вокруг `index`."""
    lo = max(0, index - window)
    hi = min(len(tokens), index + window + 1)
    for pos in range(lo, hi):
        if pos == index:
            continue
        raw_tok = tokens[pos][0]
        for sub in raw_tok.split("-"):
            if _SCIENCE_HEAD_RE.match(_norm_ru(sub)):
                return True
    return False


def _is_particle_eponym(tokens: list[tuple[str, int, int]], index: int) -> bool:
    """Проверка составных имён `фон Нейман`, `де Бройль`, `де Морган`."""
    if index <= 0:
        return False
    prev = _norm_ru(tokens[index - 1][0])
    cur = _norm_ru(tokens[index][0])
    return any(prev == particle and cur in forms for particle, forms in _PARTICLE_SURNAME_PAIRS)


def _is_protected_scientist_token(
    line: str,
    tokens: list[tuple[str, int, int]],
    index: int,
    *,
    has_student_ctx: bool | None = None,
) -> bool:
    """Защищена ли фамилия учёного в данном токене с жёстким приоритетом ПДн."""
    raw_word, _start, end = tokens[index]
    norm = _norm_ru(raw_word)

    if _KNOWN_LEAKED_SURNAMES_RE.fullmatch(raw_word):
        return False

    student_ctx = (
        has_student_ctx
        if has_student_ctx is not None
        else bool(_STUDENT_CONTEXT_RE.search(line))
    )
    if student_ctx:
        return False

    # Инициалы сразу после слова (`Гаусс И.И.`, `Ом А.В.`) — это персона, не эпоним.
    tail = line[end : end + 12]
    if re.match(r"\s+[А-ЯЁ]\.(?:\s*[А-ЯЁ]\.)?", tail):
        return False

    # Уровень 1: однозначный эпоним или дефисная пара.
    if _is_hyphen_eponym(norm) or norm in _SCIENTIST_EPONYM_FORMS:
        return True

    # Частицы `фон Нейман`, `де Бройль`, `де Морган`.
    if _is_particle_eponym(tokens, index):
        return True

    # Уровень 2: короткая/омонимичная фамилия — только рядом с родовым научным термином.
    if norm in _AMBIGUOUS_SCIENTIST_FORMS and _has_science_head_nearby(tokens, index, window=3):
        return True

    return False


# --- Публичные вспомогательные функции -----------------------------------------

def public_tags(tags: list[str] | None) -> list[str]:
    """Теги для публичного API: без служебных маркеров (`anonymous-source`)."""
    return [str(tag) for tag in (tags or []) if str(tag) not in INTERNAL_TAGS]


PLACEHOLDER_VALUES = frozenset(
    {
        "", "-", "—", "–", "пусто", "[пусто]", "(пусто)", "нет",
        "none", "null", "n/a", "na", "undefined",
        "не указан", "не указано", "неизвестно",
    }
)


def clean_placeholder(value: str | None) -> str:
    """`[пусто]` / `пусто` / `-` / `None` / `null` / `N/A` → пустая строка."""
    text = str(value or "").strip()
    return "" if text.lower() in PLACEHOLDER_VALUES else text


def is_official_domain(domain: str) -> bool:
    """Домен относится к официальным ресурсам МАИ."""
    value = (domain or "").strip().strip(".").lower()
    if not value:
        return False
    return any(value == item or value.endswith("." + item) for item in OFFICIAL_DOMAINS)


def is_code_at_token(token: str) -> bool:
    """Служебный `@`-тег кода/Doxygen (`@plt`, `@GLIBC_2`, `@param`)."""
    value = (token or "").lower()
    if not value:
        return False
    return value in CODE_AT_TOKENS or value.split("_")[0] in CODE_AT_TOKENS


def mask_public_contacts(
    text: str | None,
    *,
    strict: bool = False,
    phone_placeholder: str = PHONE_PLACEHOLDER,
    contact_placeholder: str = CONTACT_PLACEHOLDER,
) -> str:
    """Точечная маскировка контактов.

    При `strict=False` официальные `@mai.ru`/`mai904.ru`/`strela.mai.ru` и
    служебные `@plt`/`@GLIBC_2`/`@param` сохраняются. При `strict=True`
    (например, `anonymous-source`) маскируются все email и ссылки.
    """
    value = str(text or "")
    if not value:
        return ""
    value = _PHONE_RE.sub(phone_placeholder, value)
    value = _STUDENT_TICKET_PUBLIC_RE.sub(contact_placeholder, value)
    value = _TELEGRAM_RE.sub(contact_placeholder, value)
    value = _PUBLIC_SOCIAL_RE.sub(contact_placeholder, value)

    def _replace_email(match: re.Match[str]) -> str:
        email = match.group(0)
        if strict:
            return contact_placeholder
        domain = email.rsplit("@", 1)[-1]
        return email if is_official_domain(domain) else contact_placeholder

    def _replace_nick(match: re.Match[str]) -> str:
        token = match.group(1) or ""
        if not strict and is_code_at_token(token):
            return match.group(0)
        return contact_placeholder

    value = _EMAIL_RE.sub(_replace_email, value)
    value = _PUBLIC_NICK_RE.sub(_replace_nick, value)
    return value


def has_public_contacts(text: str | None, *, strict: bool = False) -> bool:
    """Есть ли в тексте телефон/почта/личная ссылка/ник/студбилет."""
    value = str(text or "")
    if not value:
        return False
    if _PHONE_RE.search(value) or _STUDENT_TICKET_PUBLIC_RE.search(value):
        return True
    if _TELEGRAM_RE.search(value) or _PUBLIC_SOCIAL_RE.search(value):
        return True
    for match in _EMAIL_RE.finditer(value):
        if strict or not is_official_domain(match.group(0).rsplit("@", 1)[-1]):
            return True
    for match in _PUBLIC_NICK_RE.finditer(value):
        if strict or not is_code_at_token(match.group(1) or ""):
            return True
    return False


def sanitize_public_fields(
    *, title: str | None, description: str | None, strict: bool = False
) -> tuple[str, str]:
    """Санитайзер публичных полей для входа в пайплайн скрапера."""
    return (
        mask_public_contacts(title, strict=strict),
        mask_public_contacts(description, strict=strict),
    )


def _mask_links_and_contacts(text: str) -> str:
    """Строгое маскирование всех ссылок/профилей/контактов (вкл. @mai.ru)."""
    text = _GIT_RE.sub(REDACTED, text)
    text = _TELEGRAM_RE.sub(REDACTED, text)
    text = _SOCIAL_RE.sub(REDACTED, text)
    text = _EMAIL_RE.sub(REDACTED, text)
    text = _PHONE_RE.sub(REDACTED, text)
    return _NICK_RE.sub(REDACTED, text)


def mask_contacts(text: str) -> str:
    """Строгая публичная обёртка backend: e-mail, телефоны, ссылки, @ники → `[скрыто]`."""
    if not text:
        return ""
    return _mask_links_and_contacts(str(text))


def is_anonymous_material(tags: list[str] | None) -> bool:
    """Материал пришёл из студенческого архива (`anonymous-source`)."""
    return ANONYMOUS_TAG in {str(tag) for tag in (tags or [])}


def is_anonymous_source(source: dict[str, Any] | None) -> bool:
    """Включён ли для источника строгий режим анонимизации студентов."""
    config = (source or {}).get("config_json") or {}
    return bool(config.get(ANONYMIZE_FLAG))


def extract_institute_number(*values: str | None) -> int | None:
    """Номер института МАИ из шифра группы (`М3О` → 3, `М8О` → 8)."""
    for value in values:
        if not value:
            continue
        for match in _GROUP_INSTITUTE_RE.finditer(str(value)):
            number = int(match.group(1))
            if 1 <= number <= 12:
                return number
    return None


def institute_from_department(text: str | None) -> int | None:
    """Номер института по коду кафедры из текста (`402` → 4, `1101` → 11)."""
    match = _DEPARTMENT_RE.search(str(text or ""))
    if not match:
        return None
    code = match.group(1)
    number = int(code[:1]) if len(code) == 3 else int(code[:2])
    return number if 1 <= number <= 12 else None


def neutral_description() -> str:
    """Публичное описание для любого студенческого архива — без URL и ника."""
    return NEUTRAL_STUDENT_DESCRIPTION


def has_useful_text(text: str, minimum: int = MIN_USEFUL_TEXT_CHARS) -> bool:
    """Достаточно ли содержательного текста (отсекает сканы и пустышки)."""
    compact = re.sub(r"\s+", " ", str(text or "")).strip()
    return len(compact) >= max(1, minimum)


# --- Проверка строк и маскирование --------------------------------------------

PERSONAL_JOURNAL_RE = re.compile(
    r"(?i)\b(?:журнал\w*\s+(?:групп[ыа]|посещаемост|успеваемост)"
    r"|отметк\w*\s+посещаемост"
    r"|ведомост[ьи]\s+(?:оценок|посещаемост|успеваемост))"
)


def is_personal_journal(*texts: str | None) -> bool:
    """В описании Vision/тексте — персональный журнал посещаемости/ведомость оценок."""
    return any(PERSONAL_JOURNAL_RE.search(str(value or "")) for value in texts)


def _line_is_student_identity(line: str) -> bool:
    """Строка — подпись автора-студента, а не фраза «студенты выполняют…»."""
    without_label = _STUDENT_LABEL_RE.sub("", line, count=1)
    if not without_label.strip():
        return False
    if _GROUP_ANY_RE.search(line) or _GROUP_SHORT_DETECT_RE.search(line) or _STUDENT_ID_RE.search(line):
        return True
    if _PERSON_INITIALS_RE.search(without_label) or _PERSON_FULL_RE.search(without_label):
        return True
    return bool(re.match(r"\s*[:：\-–—]", without_label))


def _is_surname_line(line: str) -> bool:
    """Строка целиком — фамилия (или «Фамилия И.О.») на титульнике/в подписи.

    С учётом `P1-24`:
    * `Эйлер И.И.`, `Ом А.В.`, `Гаусс И.И.` → `True` (приоритет ФИО над whitelist);
    * `Электродинамика` (1 токен из `_TITLE_KEEP_WORDS`) → `False`;
    * `Ряд Тейлора`, `Закон Кирхгофа`, `Сила Лоренца`, `Интеграл Дирихле`,
      `Закон Ома` (научный термин + защищённый учёный) → `False`;
    * `Довженко`, `Клименко`, `Рябинин`, `Рыбоненко` → `True`.
    """
    raw = (line or "").strip()
    if _TEACHER_LINE_RE.match(raw):
        return False
    text_value = raw.strip(".,;:()[]«»\"'")
    if not text_value or len(text_value) > 40:
        return False
    if _PERSON_INITIALS_RE.fullmatch(text_value) or _PERSON_FULL_RE.fullmatch(text_value):
        return True

    tokens_raw = text_value.split()
    if not 1 <= len(tokens_raw) <= 3:
        return False

    token_spans = [(m.group(0), m.start(), m.end()) for m in _TOKEN_SPAN_RE.finditer(text_value)]
    has_student_ctx = bool(_STUDENT_CONTEXT_RE.search(text_value))

    # Проверяем формат каждого токена (как в исходном контракте).
    for token in tokens_raw:
        core = token.rstrip(".")
        if _PERSON_INITIALS_RE.fullmatch(core):
            continue
        if not re.fullmatch(r"[А-ЯЁ][а-яё\-]{2,19}", core):
            # Короткие фамилии с инициалами (`Ом А.В.`) уже пойманы выше.
            return False

    # Если есть явный научный/дисциплинный маркер (или дефисный эпоним) и нет ПДн-контекста:
    if not has_student_ctx:
        if len(tokens_raw) == 1:
            norm_single = _norm_ru(tokens_raw[0].rstrip("."))
            if norm_single in _TITLE_KEEP_WORDS or _SCIENCE_HEAD_RE.match(norm_single):
                return False
            if _is_hyphen_eponym(norm_single) and not _KNOWN_LEAKED_SURNAMES_RE.fullmatch(
                tokens_raw[0].rstrip(".")
            ):
                return False
        else:
            all_safe = True
            has_science_or_keep = False
            for idx, (tok, _s, _e) in enumerate(token_spans):
                norm_tok = _norm_ru(tok)
                if norm_tok in _TITLE_KEEP_WORDS or _SCIENCE_HEAD_RE.match(norm_tok):
                    has_science_or_keep = True
                    continue
                if _is_protected_scientist_token(
                    text_value, token_spans, idx, has_student_ctx=False
                ):
                    continue
                all_safe = False
                break
            if all_safe and has_science_or_keep:
                return False

    for token in tokens_raw:
        core = token.rstrip(".")
        if _norm_ru(core) in _TITLE_KEEP_WORDS:
            return False
    return True


def _mask_persons(text: str) -> str:
    """ФИО/инициалы/фамилия после метки — только для строк БЕЗ метки преподавателя."""
    text = _PERSON_FULL_RE.sub(REDACTED, text)
    text = _PERSON_INITIALS_RE.sub(REDACTED, text)
    return _SURNAME_AFTER_LABEL_RE.sub(lambda match: match.group("lead") + REDACTED, text)


def _mask_group_codes(text: str) -> str:
    """Маскирует полные и безопасные короткие шифры групп МАИ (не задевая `220В`/`380V`/`100К`)."""
    result = _GROUP_ANY_RE.sub(REDACTED, text)
    result = _GROUP_SHORT_WITH_YEAR_RE.sub(REDACTED, result)
    result = _GROUP_SHORT_AFTER_GR_RE.sub(lambda m: m.group("lead") + REDACTED, result)
    return _GROUP_SHORT_AFTER_WORD_RE.sub(lambda m: m.group("lead") + REDACTED, result)


def _strict_pass(text: str) -> str:
    """Второй проход: строки с остаточными ПДн гасятся целиком (кроме преподавательских)."""
    result: list[str] = []
    for line in text.split("\n"):
        if _TEACHER_LINE_RE.match(line):
            cleaned_teacher = _STUDENT_ID_RE.sub(
                lambda m: m.group("lead") + REDACTED,
                _mask_group_codes(_mask_links_and_contacts(line)),
            )
            result.append(cleaned_teacher)
            continue
        result.append(REDACTED if any(pattern.search(line) for pattern in _PII_MARKERS) else line)
    return "\n".join(result)


def residual_pii(text: str) -> list[str]:
    """Категории оставшихся ПДн (без самих значений) — для WARNING в `worker`."""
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
        ("group", _GROUP_SHORT_DETECT_RE),
        ("student_id", _STUDENT_ID_RE),
        ("person", _PERSON_INITIALS_RE),
    )
    hits: list[str] = []
    for line in str(text).split("\n"):
        if _TEACHER_LINE_RE.match(line):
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
    """Есть ли в тексте контакты/ссылки на личные профили/шифр группы/студбилет/ФИО."""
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
    """После затёртой строки авторства гасит ФИО на следующей(их) строке(ах)."""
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


# --- Инлайн-правила студенческих подписей (W0-01 + P1-24) ----------------------

_STUDENT_SIGNATURE_RE = re.compile(
    _LINE_PREFIX
    + r"(?:(?:работу\s+)?выполнил(?:а|и)?"
    r"|студент(?:ка|ки|ы)?"
    r"|обучающ(?:ийся|аяся|иеся|егося|ейся)"
    r"|исполнитель"
    r"|ст\.?\s*гр(?:\.|уппы)"
    r"|студенческий\s+билет"
    r"|студ\.?\s*билет"
    r"|номер\s+студенческого\s+билета"
    r"|№\s*студ(?:енческого)?\.?\s*билета"
    r"|зач[её]тн(?:ая|ой)\s+книжк[аи]"
    r"|шифр(?:\s+группы)?)(?![А-Яа-яЁёA-Za-z])",
    re.IGNORECASE,
)
_SIGNATURE_TAIL_SURNAME_RE = re.compile(
    r"^\s*(?:(?:студент(?:ка)?|гр\.?|группы)\s*)*"
    r"[А-ЯЁ][а-яё\-]{2,20}(?:\s+[А-ЯЁ]\.(?:\s*[А-ЯЁ]\.)?)?\s*[.,;]?\s*$"
)
_SURNAME_TOKEN = (
    r"[А-ЯЁ][а-яё\-]{2,20}(?:\s+[А-ЯЁ]\.(?:\s*[А-ЯЁ]\.)?)?"
    r"(?![а-яё\-])(?!\s+[а-яё])"
)
_GROUP_TAIL_NAME_TOKEN = (
    r"(?P<first>[А-ЯЁ][а-яё\-]{2,20})(?P<init>\s+[А-ЯЁ]\.(?:\s*[А-ЯЁ]\.)?)?(?![А-Яа-яЁё\-])"
)
_STUDENT_GROUP_SURNAME_RE = re.compile(
    r"(?P<lead>(?:(?i:студент\w*)\s+)?(?i:гр\.|группы|группа)\s*\[скрыто\][\s,:;\-–—]*)"
    + _GROUP_TAIL_NAME_TOKEN
)
_STUDENT_INLINE_SURNAME_RE = re.compile(
    r"(?P<lead>(?i:(?<![А-Яа-яЁё])студент(?:ка|ки|ы)?)\s+)"
    + _GROUP_TAIL_NAME_TOKEN
)
_DONE_BY_SURNAME_RE = re.compile(
    r"(?P<lead>(?i:выполнил[аи]?)\s*[:\-–—]?\s*(?:(?i:студент(?:ка)?)\s+)?)(?P<name>"
    + _SURNAME_TOKEN
    + r")"
)
_LEARNER_SURNAME_RE = re.compile(
    r"(?P<lead>(?i:обучающ(?:ийся|аяся))\s*[:\-–—]?\s*)(?P<name>" + _SURNAME_TOKEN + r")"
)
_SIGNATURE_TABLE_NAMES_RE = re.compile(
    r"(?P<lead>(?i:фамили[яийюеямх]*)\s*:?\s*)"
    r"(?P<names>[А-ЯЁ][а-яё\-]{2,20}(?:\s+[А-ЯЁ]\.(?:\s*[А-ЯЁ]\.)?)?"
    r"(?:\s*(?:,|\bи\b)\s*[А-ЯЁ][а-яё\-]{2,20}(?:\s+[А-ЯЁ]\.(?:\s*[А-ЯЁ]\.)?)?)*)"
)
_SIGNATURE_CONTEXT_RE = re.compile(r"(?i)(?:подпис|штамп|основн\w+\s+надпис)")


def _student_signature_line(line: str) -> bool:
    """Строка — подпись студента, а не текст лекции."""
    match = _STUDENT_SIGNATURE_RE.match(line)
    if not match:
        return False
    tail = line[match.end() :]
    if not tail.strip():
        return False
    if _GROUP_ANY_RE.search(line) or _GROUP_SHORT_DETECT_RE.search(line) or _GROUP_SHORT_TITLE_RE.search(tail):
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
    if _norm_ru(first) in _TITLE_KEEP_WORDS and not match.group("init"):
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
        line = _STUDENT_INLINE_SURNAME_RE.sub(_mask_group_tail_name, line)
        line = _DONE_BY_SURNAME_RE.sub(_mask_name_group, line)
        line = _LEARNER_SURNAME_RE.sub(_mask_name_group, line)
        if _SIGNATURE_CONTEXT_RE.search(line):
            line = _SIGNATURE_TABLE_NAMES_RE.sub(lambda m: m.group("lead") + REDACTED, line)
        out_lines.append(line)
    return "\n".join(out_lines)


def _strip_lone_surnames(text: str) -> str:
    """Убирает одиночные фамилии из заголовка/короткой строки с учётом whitelist учёных.

    * Lookahead синхронизирован между backend и scraper (`|\\(`).
    * Союзы/предлоги (`и`, `или`, `а`, `но`, `с`, `к`, `от`, `на`, `по`) НЕ спасают
      следующую/предыдущую фамилию (`Рябинин и Мазурина` → обе вырезаются).
    * Фамилии учёных уровня 1 и уровня 2 (в научном контексте) сохраняются,
      если нет маркеров студента/подписи или инициалов.
    """
    value = str(text or "")
    if not value:
        return ""
    tokens = [(m.group(0), m.start(), m.end()) for m in _TOKEN_SPAN_RE.finditer(value)]
    if not tokens:
        return value

    has_student_ctx = bool(_STUDENT_CONTEXT_RE.search(value))
    replacements: list[tuple[int, int]] = []

    for idx, (word, start, end) in enumerate(tokens):
        if not re.fullmatch(r"[А-ЯЁ][а-яё\-]{2,25}", word):
            continue
        # Не часть другого кириллического/дефисного слова.
        if start > 0 and (value[start - 1].isalpha() or value[start - 1] in "_-"):
            continue
        if end < len(value) and (value[end].isalpha() or value[end] in "_-"):
            continue

        # Вырезанные ПДн-фамилии — безусловно.
        if _KNOWN_LEAKED_SURNAMES_RE.fullmatch(word):
            replacements.append((start, end))
            continue

        norm = _norm_ru(word)
        if norm in _TITLE_KEEP_WORDS or _SCIENCE_HEAD_RE.match(norm):
            continue

        if _is_protected_scientist_token(value, tokens, idx, has_student_ctx=has_student_ctx):
            continue

        # Синхронизированный lookahead: строчное слово (кроме союзов/предлогов) или `(`.
        after = value[end:]
        if after.startswith(" ") or after.startswith("\t"):
            tail_match = re.match(r"^[ \t]+([а-яё]+|\()", after)
            if tail_match:
                next_word = tail_match.group(1)
                if next_word == "(" or _norm_ru(next_word) not in _NON_SAVING_NEXT_WORDS:
                    continue

        replacements.append((start, end))

    if not replacements:
        return value
    pieces: list[str] = []
    cursor = 0
    for start, end in replacements:
        pieces.append(value[cursor:start])
        pieces.append(" ")
        cursor = end
    pieces.append(value[cursor:])
    return "".join(pieces)


def sanitize_text(
    text: str,
    *,
    owner_login: str = "",
    repo_name: str = "",
    redact_student_names: bool = True,
    strict: bool = False,
) -> str:
    """Вырезает ПДн студентов из текста, сохраняя строки преподавателя и учёных."""
    if not text:
        return ""

    lines = str(text).replace("\r\n", "\n").replace("\r", "\n").split("\n")
    cleaned: list[str] = []
    teacher_budget = 0
    for line in lines:
        if _TEACHER_LINE_RE.match(line):
            teacher_budget = (
                0 if _PERSON_INITIALS_RE.search(line) or _PERSON_FULL_RE.search(line) else 2
            )
            cleaned.append(
                _STUDENT_ID_RE.sub(
                    lambda m: m.group("lead") + REDACTED,
                    _mask_group_codes(_mask_links_and_contacts(line)),
                )
            )
            continue
        if teacher_budget > 0 and line.strip() and looks_like_person(line):
            teacher_budget -= 1
            cleaned.append(_mask_links_and_contacts(line))
            continue
        teacher_budget = 0
        if _is_surname_line(line):
            cleaned.append(REDACTED)
            continue
        if _STUDENT_LABEL_RE.match(line) and _line_is_student_identity(line):
            cleaned.append(REDACTED)
            continue
        masked = _mask_persons(_mask_links_and_contacts(line))
        masked = _STUDENT_ID_RE.sub(lambda m: m.group("lead") + REDACTED, masked)
        masked = _mask_group_codes(masked)
        if len(masked.strip()) <= 80:
            masked = _strip_lone_surnames(masked)
        cleaned.append(masked)

    if redact_student_names:
        cleaned = _redact_names_after_labels(cleaned)

    result = _mask_group_codes("\n".join(cleaned))
    result = _STUDENT_ID_RE.sub(lambda m: m.group("lead") + REDACTED, result)
    result = _mask_inline_student_signatures(result)
    result = _KNOWN_LEAKED_SURNAMES_RE.sub(REDACTED, result)
    if strict:
        result = _strict_pass(result)
    return _sub_identity(result, owner_login, repo_name)


def sanitize_student_pii(text: str) -> str:
    """Мягкая очистка ПДн студентов для НЕ-`anonymous-source` материалов."""
    if not text:
        return ""
    value = str(text).replace("\r\n", "\n").replace("\r", "\n")
    value = _mask_links_and_contacts(value)
    value = _STUDENT_ID_RE.sub(lambda m: m.group("lead") + REDACTED, value)

    lines = value.split("\n")
    cleaned: list[str] = []
    for line in lines:
        if _TEACHER_LINE_RE.match(line):
            cleaned.append(_mask_group_codes(line))
            continue
        if _student_signature_line(line):
            cleaned.append(REDACTED)
            continue
        cleaned.append(line)
    cleaned = _redact_names_after_labels(cleaned)

    result = _mask_group_codes("\n".join(cleaned))
    result = _mask_inline_student_signatures(result)
    return _KNOWN_LEAKED_SURNAMES_RE.sub(REDACTED, result)


# --- Заголовки и имена файлов --------------------------------------------------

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
_LAB_TITLE_RE = re.compile(r"^\s*лр\s*[№\-–—]?\s*(\d{1,3})(?!\d)", re.IGNORECASE)
_LECTURE_TITLE_RE = re.compile(r"^\s*лекц\w*\s*[№\-–—]?\s*(\d{1,3})(?!\d)", re.IGNORECASE)
_KNOWN_LEAKED_LATIN_RE = re.compile(
    r"(?i)(?<![a-z])(?:esmedlyaev|esmedlyev|esmsedlyev|lyabina|sorokin)(?![a-z])"
)
_LATIN_NAME_CONTEXT_RE = re.compile(
    r"(?i)(?:^|[\s(\[])(?:lr|lab|kp|kr)\s*[№_\-–—]?\s*\d{0,3}(?!\w)"
)
_LATIN_LAB_TITLE_RE = re.compile(
    r"^\s*(?:lr|lab)\s*[№_\-–—]?\s*(\d{1,3})(?!\d)(.*)$", re.IGNORECASE | re.DOTALL
)
_LATIN_KP_TITLE_RE = re.compile(r"^\s*(?:kp|kr)(?![A-Za-z])(.*)$", re.IGNORECASE | re.DOTALL)
_NUM_LATIN_LAB_RE = re.compile(
    r"^\s*(\d{1,3})\s+[A-Z][a-z'\-]{3,24}(?:\s+[A-Z][a-z'\-]{3,24})?\s*$"
)


def _strip_latin_surnames(text: str) -> str:
    """Убирает латинские фамилии студентов, сохраняя `_LATIN_TITLE_KEEP_WORDS`."""

    def _keep(match: re.Match[str]) -> str:
        word = match.group(0)
        return word if word.lower() in _LATIN_TITLE_KEEP_WORDS else " "

    return re.sub(
        r"(?<![A-Za-zА-Яа-яЁё0-9_])[A-Z][a-z'\-]{3,24}(?![A-Za-zА-Яа-яЁё0-9_])",
        _keep,
        text,
    )


def _drop_leading_latin_word(text: str) -> str:
    raw = str(text or "")
    match = re.match(r"^\s*([A-Za-z][A-Za-z'\-]{2,24})\b(.*)$", raw, re.DOTALL)
    if not match:
        return raw
    if match.group(1).lower() in _LATIN_TITLE_KEEP_WORDS:
        return raw
    return match.group(2)


def _canonical_lab_title(value: str) -> str:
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


def _cleanup_title_punctuation(value: str) -> str:
    """Схлопывает пустые кавычки/скобки (`« »`, `""`, `()`) и висячие запятые."""
    text = value
    text = re.sub(r"«\s*»|“\s*”|„\s*“|\"\s*\"|'\s*'|\(\s*\)", " ", text)
    text = re.sub(r"«\s+", "«", text)
    text = re.sub(r"\s+»", "»", text)
    text = re.sub(r"\(\s*[,.;:]\s*", "(", text)
    text = re.sub(r"\s*[,;:]\s*\)", ")", text)
    text = re.sub(r"\(\s+", "(", text)
    text = re.sub(r"\s+\)", ")", text)
    text = re.sub(r"«\s*»|“\s*”|„\s*“|\"\s*\"|'\s*'|\(\s*\)", " ", text)
    text = re.sub(r"\s*,\s*(?:,\s*)+", ", ", text)
    text = re.sub(r"([:;])\s*,+", r"\1", text)
    text = re.sub(r"\s+,", ",", text)
    # Сохраняем внутрисловные дефисы (`Био-Савара`, `Рунге-Кутты`), чистим только разделительные.
    text = re.sub(r"(?:^|\s)[\-–—·•|]+(?:\s|$)", " ", text)
    text = re.sub(r"[_]+", " ", text)
    text = re.sub(r"\s{2,}", " ", text)
    return text.strip(" .,:;-–—")


def sanitize_title(title: str, *, owner_login: str = "", repo_name: str = "") -> str:
    """Публичный заголовок: без ФИО студента, шифра группы, ника и ссылок."""
    value = fix_mojibake(str(title or ""))
    value = _ANY_URL_RE.sub(" ", value)
    value = _mask_links_and_contacts(value)
    value = _mask_group_codes(value)
    value = _GROUP_SHORT_TITLE_RE.sub(" ", value)
    value = _KNOWN_LEAKED_LATIN_RE.sub(" ", value)
    value = _sub_identity(value, owner_login, repo_name)
    value = _PERSON_FULL_RE.sub(" ", value)
    value = _PERSON_INITIALS_RE.sub(" ", value)
    value = _strip_lone_surnames(value)
    if _LATIN_NAME_CONTEXT_RE.search(value):
        value = _strip_latin_surnames(value)
    value = _cleanup_title_punctuation(value)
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
    stem = _mask_links_and_contacts(stem)
    stem = _mask_group_codes(stem)
    stem = _GROUP_SHORT_TITLE_RE.sub(" ", stem)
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
    "ANONYMIZE_FLAG",
    "ANONYMOUS_TAG",
    "CODE_AT_TOKENS",
    "CONTACT_PLACEHOLDER",
    "INTERNAL_TAGS",
    "MIN_USEFUL_TEXT_CHARS",
    "NEUTRAL_STUDENT_DESCRIPTION",
    "OFFICIAL_DOMAINS",
    "PERSONAL_JOURNAL_RE",
    "PHONE_PLACEHOLDER",
    "PLACEHOLDER_VALUES",
    "REDACTED",
    "SQL_CONTACT_PATTERN",
    "clean_placeholder",
    "contains_pii",
    "extract_institute_number",
    "fix_mojibake",
    "has_public_contacts",
    "has_useful_text",
    "institute_from_department",
    "is_anonymous_material",
    "is_anonymous_source",
    "is_code_at_token",
    "is_official_domain",
    "is_personal_journal",
    "looks_like_person",
    "mask_contacts",
    "mask_public_contacts",
    "neutral_anonymous_filename",
    "neutral_description",
    "public_tags",
    "residual_pii",
    "sanitize_filename",
    "sanitize_public_fields",
    "sanitize_student_pii",
    "sanitize_text",
    "sanitize_title",
]
