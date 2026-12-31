"""Регулярные выражения и базовые константы `mai_common.privacy_core` (чистый stdlib)."""
from __future__ import annotations

import re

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
        "plt", "got", "gotplt", "glibc", "param", "tparam", "return", "returns",
        "retval", "brief", "details", "todo", "note", "see", "since",
        "author", "date", "version", "file", "class", "struct", "enum", "typedef",
        "define", "include", "warning", "deprecated", "throws", "exception", "code",
        "endcode", "mainpage", "page", "section", "subsection", "ref", "anchor",
        "link", "endlink", "copydoc", "overload", "pure", "virtual", "property",
        "interface", "protocol", "namespace", "package", "private", "public",
        "protected", "static", "final", "abstract", "synthesize", "selector",
        "encode", "import", "implementation", "end", "autoreleasepool", "try",
        "catch", "finally", "throw", "synchronized", "available", "dynamic",
        "optional", "required", "compatibility_alias", "defs", "objc", "superclass",
        "override", "suppresswarnings", "dataclass", "staticmethod", "classmethod",
        "abstractmethod", "lru_cache", "pytest", "fixture", "mark", "router",
        "app", "celery_app", "validator", "field_validator", "model_validator",
        "cached_property", "contextmanager", "asynccontextmanager", "wraps",
        "total_ordering", "runtime_checkable", "component", "service",
        "repository", "controller", "autowired", "test", "bean",
        "vitos", "karma", "mbp", "entry", "macbook", "mail",
    }
)

#: Регэксп для SQL-отбора кандидатов (`~*`).
SQL_CONTACT_PATTERN = (
    r"(@[A-Za-z0-9_]{3,}|t\.me/|vk\.com/"
    r"|[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}|\+7[ (]?\d{3})"
)

PLACEHOLDER_VALUES = frozenset(
    {
        "", "-", "—", "–", "пусто", "[пусто]", "(пусто)", "нет",
        "none", "null", "n/a", "na", "undefined",
        "не указан", "не указано", "неизвестно",
    }
)

# --- Контакты, ссылки, локальные пути и секреты --------------------------------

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

# Локальные пути ОС (Windows/macOS/Linux/WSL/file:// + bash/zsh приглашения)
_LOCAL_PATH_RE = re.compile(
    r"(?:file:///+(?:[A-Za-z]:[/\\]{1,2})?(?:Users|home|mnt/[a-z]/Users)[/\\]{1,2}[^\s\"'<>)\],;]*"
    r"|[A-Za-z]:[/\\]{1,2}Users[/\\]{1,2}[^\s\"'<>)\],;]*"
    r"|/mnt/[a-z]/Users/[^\s\"'<>)\],;]*"
    r"|/Users/[^\s\"'<>)\],;]*"
    r"|/home/[^\s\"'<>)\],;]*"
    r"|[A-Za-z0-9._-]+@[A-Za-z0-9._-]+:(?:~(?:/[^\s$#]*)?|/[^\s$#]*)[$#])",
    re.IGNORECASE,
)

# Секреты, API-ключи и токены доступа
_SECRET_TOKEN_RE = re.compile(
    r"(?i)(?:api[_-]?key|apikey|secret[_-]?key|access[_-]?token|auth[_-]?token|password|passwd|bot_token)"
    r"\s*[:=]\s*['\"]([A-Za-z0-9_\-./+=]{12,128})['\"]"
    r"|\b(?:sk-[A-Za-z0-9_\-]{20,}|ghp_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{30,}"
    r"|xox[baprs]-[A-Za-z0-9-]{20,}|AIza[0-9A-Za-z\-_]{35}|(?:AKIA|ASIA)[0-9A-Z]{16})\b"
    r"|\bBearer\s+[A-Za-z0-9\-._~+/]+=*"
)
_SECRET_ASSIGN_RE = re.compile(
    r"(?i)((?:api[_-]?key|apikey|secret[_-]?key|access[_-]?token|auth[_-]?token|password|passwd|bot_token)"
    r"\s*[:=]\s*['\"])([A-Za-z0-9_\-./+=]{12,128})(['\"])"
)

# --- Шифры учебных групп и студбилеты -----------------------------------------

_GROUP_INSTITUTE_RE = re.compile(
    r"(?<![А-Яа-яЁёA-Za-z0-9])[МM]\s*(\d{1,2})\s*[ОOо0](?![\d])"
)
_DEPARTMENT_RE = re.compile(r"(?:кафедр[аы]|каф\.)\s*№?\s*(\d{3,4})", re.IGNORECASE)

_GROUP_VARIANT_A = (
    r"(?:[МMТT]\s*(?:1[0-4]|[1-9])|(?:1[0-4]|[1-9])\s*[МM])\s*[ОOо0ВBвЗ3]\s*[-–—]\s*"
    r"\d{2,3}(?:\.\d{1,2})?(?:\.?[А-ЯЁA-Zа-яё]{1,4}(?![А-ЯЁA-Zа-яё]))?"
    r"(?:\s*[-–—]\s*\d{2,4}(?!\d))?"
)
_GROUP_VARIANT_B = (
    r"(?:1[0-4]|[1-9])\s*[ОOВB]\s*[-–—]\s*\d{3}\.?[А-ЯЁA-Zа-яё]{1,4}(?![А-ЯЁA-Zа-яёa-z])"
    r"(?:\s*[-–—]\s*\d{2,4}(?!\d))?"
)
_GROUP_VARIANT_C = (
    r"[МMТT]\s*\d{1,2}\s*[ОOо0](?![\d])\s*"
    r"(?:[-–—]?\s*\d{2,3}\s*[А-ЯЁA-Zа-яё]?)?"
    r"(?:[-–—]?\s*\d{2}(?![\d]))?"
)
_GROUP_VARIANT_D = (
    r"30\s*[-–—]\s*\d{3}(?:\.?[А-ЯЁA-Zа-яё]{1,4}(?![А-ЯЁA-Zа-яёa-z]))?"
    r"(?:\s*[-–—]\s*\d{2,4}(?!\d))?"
    r"(?![А-ЯЁA-Zа-яёa-z0-9]|\s*(?:мм|см|дм|км|м\b|кг|Вт|кВт|В\b|А\b|Гц|кГц|МГц|°|%))"
)
_GROUP_ANY_RE = re.compile(
    r"(?<![0-9A-Za-zА-Яа-яЁё])(?:"
    + _GROUP_VARIANT_A
    + "|"
    + _GROUP_VARIANT_B
    + "|"
    + _GROUP_VARIANT_C
    + "|"
    + _GROUP_VARIANT_D
    + ")"
)

#: OCR/Vision-подмены шифров групп МАИ (`МЗО-109БЗ-25`, `Н30-109БП-25`, `30-111БВ-25`,
#: `430-105 6Д-25`, `МЗО 111БВ 25`). Безопасен для `220В`/`380V`/`100К`.
_OCR_GROUP_FUZZY_RE = re.compile(
    r"(?<![0-9A-Za-zА-Яа-яЁё])(?:"
    r"[МMТTНH][0-9ОOоЗ3]{1,2}[ОOо0ВBвЗ3][\s\-–—]+\d{2,3}(?:\.\d{1,2})?"
    r"(?:[\s\-–—]*[А-ЯЁA-Zа-яё0-9]{1,4})?(?:[\s\-–—]+\d{2,4})?"
    r"|(?:[1-9]|1[0-4])0[-–—]\d{3}[\s.]?[А-ЯЁA-Z0-9]{1,4}[-–—]\d{2}"
    r"|\d{3}[-–—]\d{3}\s+[0-9А-ЯЁA-Z]{1,4}[-–—]\d{2}"
    r")(?![0-9A-Za-zА-Яа-яЁё])"
)

#: Короткий шифр в заголовке (`409B`, `211Б-23`, `30-109Б`): не трогает `220В`, `380В`, `100А`, `220К`.
_GROUP_SHORT_TITLE_RE = re.compile(
    r"(?<![0-9A-Za-zА-Яа-яЁё])(?:"
    r"(?:1[0-4]|[1-9])0[-–—]\s*\d{3}[A-ZА-ЯЁa-zа-яё]{0,4}(?:[-–—]\d{2})?"
    r"|\d{3}(?:[A-ZА-ЯЁ]{1,2}[-–—]\d{2}|[БС][А-ЯЁ]{1,2}|[BБСМТ])"
    r")(?![0-9A-Za-zА-Яа-яЁё])"
)
_GROUP_SHORT_WITH_YEAR_RE = re.compile(
    r"(?<![0-9A-Za-zА-Яа-яЁё])(?:(?:1[0-4]|[1-9])0[-–—]\s*)?\d{3}[A-ZА-ЯЁa-zа-яё]{1,2}[-–—]\d{2}(?![0-9A-Za-zА-Яа-яЁё])"
)
_GROUP_SHORT_AFTER_GR_RE = re.compile(
    r"(?P<lead>(?<![А-Яа-яЁё])гр\.\s*(?:№\s*)?)"
    r"(?P<code>(?:(?:1[0-4]|[1-9])0[-–—]\s*)?\d{3}[A-ZА-ЯЁa-zа-яё]{0,3}(?:[-–—]\d{2})?)(?![0-9A-Za-zА-Яа-яЁё])",
    re.IGNORECASE,
)
_GROUP_INCOMPLETE_AFTER_GR_RE = re.compile(
    r"(?P<lead>(?<![А-Яа-яЁё])гр\.\s*(?:№\s*)?)"
    r"(?P<code>(?:[МMТTНH]?\d{1,2}[ОOо0ВBвЗ3]?[-–—]+))(?![0-9A-Za-zА-Яа-яЁё])",
    re.IGNORECASE,
)
_GROUP_SHORT_AFTER_WORD_RE = re.compile(
    r"(?P<lead>(?<![А-Яа-яЁё])групп\w*\s+(?:№\s*)?)"
    r"(?P<code>(?:(?:1[0-4]|[1-9])0[-–—]\s*)?\d{3}[A-ZА-ЯЁa-zа-яё]{1,3}(?:[-–—]\d{2})?)(?![0-9A-Za-zА-Яа-яЁё])",
    re.IGNORECASE,
)
_GROUP_SHORT_DETECT_RE = re.compile(
    r"(?:"
    r"(?<![0-9A-Za-zА-Яа-яЁё])(?:(?:1[0-4]|[1-9])0[-–—]\s*)?\d{3}[A-ZА-ЯЁa-zа-яё]{1,2}[-–—]\d{2}(?![0-9A-Za-zА-Яа-яЁё])"
    r"|(?<![А-Яа-яЁё])гр\.\s*(?:№\s*)?(?:(?:(?:1[0-4]|[1-9])0[-–—]\s*)?\d{3}[A-ZА-ЯЁa-zа-яё]{0,3}(?:[-–—]\d{2})?|[МMТTНH]?\d{1,2}[ОOо0ВBвЗ3]?[-–—]+)(?![0-9A-Za-zА-Яа-яЁё])"
    r"|(?<![А-Яа-яЁё])групп\w*\s+(?:№\s*)?(?:(?:1[0-4]|[1-9])0[-–—]\s*)?\d{3}[A-ZА-ЯЁa-zа-яё]{1,3}(?:[-–—]\d{2})?(?![0-9A-Za-zА-Яа-яЁё])"
    r")",
    re.IGNORECASE,
)


def _looks_like_group_code(token: str) -> bool:
    """Проверяет OCR-вариант шифра группы (`МЗО-109БЗ-25`, `Н30-109БП-25`, `30-111БВ-25`)."""
    raw = str(token or "").strip()
    if not raw or not _OCR_GROUP_FUZZY_RE.fullmatch(raw):
        return False
    norm = (
        raw.upper()
        .replace("З", "3")
        .replace("О", "O")
        .replace("Н", "M")
        .replace("H", "M")
    )
    if re.search(r"^\d{3}[-–—]\d{3}\s+[0-9A-ZА-ЯЁ]{1,4}[-–—]\d{2}$", raw.upper()):
        return True
    if re.search(r"^(?:[1-9]|1[0-4])0[-–—]\d{3}", raw):
        return True
    return bool(
        re.search(r"^[MМТT](?:1[0-4]|[1-9])[OО0ВB][-–—\s]+\d{2,3}", norm)
        or re.search(r"^[MМТT](?:1[0-4]|[1-9])[OО0ВB]$", norm)
    )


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

# --- Метки, ФИО, lookbehind без `_` и OCR-инициалы -----------------------------

_LINE_PREFIX = r"^[ \t]*(?:(?:/{2,}|\*|/\*+|#|\d{1,3}\s*[.)*])\s*)*"
_BOUNDARY_L = r"(?<![0-9A-Za-zА-Яа-яЁё])"
_BOUNDARY_R = r"(?![0-9A-Za-zА-Яа-яЁё])"
_CYR_INIT_CHAR = r"[А-ЯЁ]"
_OCR_INIT_CHAR = r"[А-ЯЁABCEHKMOPTX]"
_LEADING_NOISE_BEFORE_CAP_RE = re.compile(r"(?:^|(?<=\s))(_+|\d{1,3})(?=[А-ЯЁ][а-яё]{2,})")
_CAMEL_CYR_SPLIT_RE = re.compile(r"(?<=[а-яё])(?=[А-ЯЁ])")

_STUDENT_LABEL_RE = re.compile(
    _LINE_PREFIX
    + r"(?:(?:работу\s+)?выполнил(?:а|и)?"
    r"|разраб\.?|разработал(?:а|и)?|чертил(?:а|и)?"
    r"|студент(?:ка|ки|ы|ов|ам|ами)?"
    r"|исполнитель"
    r"|ст\.?\s*группы"
    r"|группа"
    r"|учебная\s+группа"
    r"|студенческий\s+билет"
    r"|студ\.?\s*билет"
    r"|номер\s+студенческого\s+билета"
    r"|№\s*студ(?:енческого)?\.?\s*билета"
    r"|шифр(?:\s+группы)?)(?![А-Яа-яЁёA-Za-z])",
    re.IGNORECASE,
)

_TEACHER_MARKER_PATTERN = (
    r"(?:проверил(?:а|и)?|пров\.?|т\.?\s*контр\.?|н\.?\s*контр\.?"
    r"|утвердил(?:а|и)?|утв\.?|составител(?:ь|и|я|ю|ем|е)?|сост\.?"
    r"|под\s+ред\.?|лектор(?:ы|а|у|ом|е)?|ст\.?\s*преп\.?|зав\.?\s*каф\.?|научн?\.?\s*рук\.?"
    r"|преподавател(?:ь|и|я|ю|ем|е)?|научный\s+руководитель|руководитель"
    r"|рецензент|консульт\.?|конс\.?|консультант|заведующий\s+кафедрой|доцент|доц\.?|профессор|проф\.?|автор\s+пособия)"
    r"(?:(?<=\.)|(?![А-Яа-яЁёA-Za-z]))"
)
_TEACHER_LINE_RE = re.compile(
    r"^[ \t]*" + _TEACHER_MARKER_PATTERN,
    re.IGNORECASE | re.MULTILINE,
)
_TEACHER_MARKER_SEARCH_RE = re.compile(
    r"(?<![А-Яа-яЁёA-Za-z])" + _TEACHER_MARKER_PATTERN,
    re.IGNORECASE,
)

_PERSON_INITIALS_RE = re.compile(
    rf"(?:{_BOUNDARY_L}[А-ЯЁ][а-яё\-]{{1,20}}[ \t]+{_OCR_INIT_CHAR}\.[ \t]*{_OCR_INIT_CHAR}\.?(?![А-Яа-яЁёA-Za-z0-9])"
    rf"|{_BOUNDARY_L}{_OCR_INIT_CHAR}\.[ \t]*{_OCR_INIT_CHAR}\.[ \t]*[А-ЯЁ][а-яё\-]{{2,20}}{_BOUNDARY_R})"
)
_PERSON_FULL_RE = re.compile(
    rf"{_BOUNDARY_L}[А-ЯЁ][а-яё\-]{{1,20}}[ \t]+[А-ЯЁ][а-яё\-]{{1,20}}"
    rf"[ \t]+[А-ЯЁ][а-яё\-]{{1,20}}{_BOUNDARY_R}"
)
_SURNAME_AFTER_LABEL_RE = re.compile(
    r"(?P<lead>(?i:гр\.|группы|группа|студент(?:ка|ки|ы)?|выполнил(?:а|и)?"
    r"|разраб(?:\.|(?![а-яёa-z]))|разработал(?:а|и)?|чертил(?:а|и)?)[\s.:,\-–—]*)"
    rf"(?P<name>[А-ЯЁ][а-яё\-]{{2,20}}(?:[ \t]+{_OCR_INIT_CHAR}\.(?:[ \t]*{_OCR_INIT_CHAR}\.)?)?)"
)

_KNOWN_LEAKED_SURNAMES_RE = re.compile(
    rf"{_BOUNDARY_L}(?:клименко|довженко|рыбоненко|рябинин[аоуы]?|мазурин[аойуы]?){_BOUNDARY_R}",
    re.IGNORECASE,
)

_STUDENT_CONTEXT_RE = re.compile(
    r"(?i)(?:студент\w*|обучающ\w*|выполнил\w*|разраб(?:\.|(?![а-яёa-z]))|разработал\w*|чертил\w*"
    r"|исполнител\w*\s*(?:[:\-–—]|[А-ЯЁ][а-яё])|подпис\w*"
    r"|фамили\w*|групп\w*|(?<![а-яёa-z])гр\.|студ\.?\s*билет\w*|студбилет\w*"
    r"|зач[её]тк\w*|зач[её]тн\w*\s+книжк\w*|ведомост\w*|журнал\w*\s+посещаемост\w*)"
)

_COLON_STUDENT_CONTEXT_RE = re.compile(
    r"(?i)(?:вариант\w*|журнал\w*|штраф\w*|выполнен\w*|выполнил\w*|студент\w*|оценк\w*|балл\w*)"
)

_BIBLIO_START_RE = re.compile(
    r"(?i)^\s*(?:\d+\.?\s*)?(?:список\s+(?:литератур\w*|источник\w*|использованн\w*\s+\w+)"
    r"|библиографическ\w*\s+список|литература|источники)\s*:?\s*$"
)
_GOST_LINE_RE = re.compile(
    r"(?:19\d\d|20[0-2]\d)\b.*(?:—\s*[А-ЯЁ]\.?:|[Сс]\.\s*\d+|\bИзд(?:-во|ательств))",
)

_STUDENT_SIGNATURE_RE = re.compile(
    _LINE_PREFIX
    + r"(?:(?:работу\s+)?выполнил(?:а|и)?"
    r"|разраб\.?|разработал(?:а|и)?|чертил(?:а|и)?"
    r"|студент(?:ка|ки|ы)?"
    r"|обучающ(?:ийся|аяся|иеся|егося|ейся)"
    r"|исполнитель"
    r"|ст\.?\s*гр(?:\.|уппы)"
    r"|студенческий\s+билет"
    r"|студ\.?\s*билет"
    r"|номер\s+студенческого\s+билета"
    r"|№\s*студ(?:енческого)?\.?\s*билета"
    r"|зач[её]тн(?:ая|ой)\s+книжк[аи]"
    r"|шифр(?:\s+группы)?)(?:(?<=\.)|(?![А-Яа-яЁёA-Za-z]))",
    re.IGNORECASE,
)
_SIGNATURE_TAIL_SURNAME_RE = re.compile(
    r"^\s*(?:(?:студент(?:ка)?|гр\.?|группы)\s*)*"
    rf"[А-ЯЁ][а-яё\-]{{2,20}}(?:\s+{_OCR_INIT_CHAR}\.(?:\s*{_OCR_INIT_CHAR}\.)?)?\s*[.,;]?\s*$"
)
_SURNAME_TOKEN = (
    rf"[А-ЯЁ][а-яё\-]{{2,20}}(?:\s+{_OCR_INIT_CHAR}\.(?:\s*{_OCR_INIT_CHAR}\.)?)?"
    r"(?![а-яё\-])(?!\s+[а-яё])"
)
_GROUP_TAIL_NAME_TOKEN = (
    rf"(?P<first>[А-ЯЁ][а-яё\-]{{2,20}})(?P<init>\s+{_OCR_INIT_CHAR}\.(?:\s*{_OCR_INIT_CHAR}\.)?)?(?![А-Яа-яЁё\-])"
)
_STUDENT_GROUP_SURNAME_RE = re.compile(
    r"(?P<lead>(?:(?i:студент\w*)\s+)?(?i:гр\.|группы|группа)\s*\[скрыто\][\s,:;\-–—]*)"
    + _GROUP_TAIL_NAME_TOKEN
)
_STUDENT_INLINE_SURNAME_RE = re.compile(
    r"(?P<lead>(?i:(?<![А-Яа-яЁё])студент(?:ка|ки|ы)?)\s+)" + _GROUP_TAIL_NAME_TOKEN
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
    rf"(?P<names>[А-ЯЁ][а-яё\-]{{2,20}}(?:\s+{_OCR_INIT_CHAR}\.(?:\s*{_OCR_INIT_CHAR}\.)?)?"
    rf"(?:\s*(?:,|\bи\b)\s*[А-ЯЁ][а-яё\-]{{2,20}}(?:\s+{_OCR_INIT_CHAR}\.(?:\s*{_OCR_INIT_CHAR}\.)?)?)*)"
)
_SIGNATURE_CONTEXT_RE = re.compile(r"(?i)(?:подпис|штамп|основн\w+\s+надпис)")

_PII_MARKERS = (
    _EMAIL_RE,
    _PHONE_RE,
    _TELEGRAM_RE,
    _NICK_RE,
    _SOCIAL_RE,
    _GIT_RE,
    _LOCAL_PATH_RE,
    _SECRET_TOKEN_RE,
    _GROUP_ANY_RE,
    _OCR_GROUP_FUZZY_RE,
    _GROUP_SHORT_DETECT_RE,
    _STUDENT_ID_RE,
    _PERSON_INITIALS_RE,
)


def mask_local_paths(text: str) -> str:
    """Маскирует локальные пути ОС и приглашения оболочки (`user@host:~/...$`)."""
    if not text:
        return ""
    return _LOCAL_PATH_RE.sub(REDACTED, str(text))


def mask_secrets(text: str) -> str:
    """Маскирует API-ключи, токены (`sk-...`, `ghp_...`) и пароли."""
    if not text:
        return ""
    value = _SECRET_ASSIGN_RE.sub(rf"\g<1>{REDACTED}\g<3>", str(text))
    return _SECRET_TOKEN_RE.sub(REDACTED, value)


def _mask_group_codes(text: str) -> str:
    """Маскирует полные, OCR-искажённые, короткие и неполные (`гр. 30-`) шифры групп МАИ."""
    result = _GROUP_ANY_RE.sub(REDACTED, text)
    result = _OCR_GROUP_FUZZY_RE.sub(
        lambda m: REDACTED if _looks_like_group_code(m.group(0)) else m.group(0),
        result,
    )
    result = _GROUP_SHORT_WITH_YEAR_RE.sub(REDACTED, result)
    result = _GROUP_SHORT_AFTER_GR_RE.sub(lambda m: m.group("lead") + REDACTED, result)
    result = _GROUP_INCOMPLETE_AFTER_GR_RE.sub(lambda m: m.group("lead") + REDACTED, result)
    return _GROUP_SHORT_AFTER_WORD_RE.sub(lambda m: m.group("lead") + REDACTED, result)

