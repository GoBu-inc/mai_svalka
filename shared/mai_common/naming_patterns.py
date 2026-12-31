"""Паттерны и словари нейминга учебных материалов (`mai_common.naming_core`, stdlib)."""
from __future__ import annotations

import re

TEXT_WINDOW = 2000
MIN_USEFUL_CHARS = 150
TITLE_MAX = 110
DESCRIPTION_MAX = 280

TYPE_LABELS: dict[str, str] = {
    "lecture": "Лекции",
    "lab": "Лабораторная работа",
    "homework": "Домашнее задание",
    "coursework": "Курсовая работа",
    "exam": "Экзаменационные билеты",
    "test": "Контрольная работа",
    "report": "Отчёт",
    "other": "Учебные материалы",
}

PHOTO_SCAN_MARKER_RE = re.compile(r"\[(?:Фото|Скан|Рукопись)\b", re.IGNORECASE)
_LEGACY_BRACKET_TAG_RE = re.compile(r"\[(?:Фото|Скан|Рукопись)[^\]]*\]", re.IGNORECASE)
_LEGACY_PAGES_RE = re.compile(r"(\d{1,4})\s*стр\.?", re.IGNORECASE)
_LEGACY_FORMAT_TOKENS = r"(?:PDF|DOCX|DOC|PPTX|PPT|XLSX|XLS|MD|TXT|TEX|IPYNB|RTF|ODT|DJVU|ZIP|RAR|7Z)"
_LEGACY_PAREN_GROUP_RE = re.compile(r"\(([^()]*)\)")
_LEGACY_FORMAT_ONLY_RE = re.compile(rf"^\s*{_LEGACY_FORMAT_TOKENS}\s*$", re.IGNORECASE)
_LEGACY_FORMAT_ITEM_RE = re.compile(rf"^\s*{_LEGACY_FORMAT_TOKENS}\s*$", re.IGNORECASE)
_TRAILING_EXT_RE = re.compile(
    r"\.(pdf|docx?|pptx?|txt|md|zip|rar|7z|djvu|rtf|odt|xlsx?|csv|tex|ipynb"
    r"|png|jpe?g|gif|bmp|webp|tiff?)$",
    re.IGNORECASE,
)

GENERIC_TITLE_RE = re.compile(
    r"^(?:(?:"
    r"учебн\w*\s+материал\w*"
    r"|учебн\w*\s+пособи[ея]"
    r"|конспект\w*"
    r"|лекци[яи]"
    r"|лабораторн\w*\s+работ\w*"
    r"|контрольн\w*\s+работ\w*"
    r"|экзаменационн\w*\s+билет\w*"
    r"|экзамен"
    r"|курсов\w*\s+(?:работ\w*|проект\w*)"
    r"|расч[её]тно[\s\-]+графическ\w*\s+работ\w*"
    r"|типов\w*\s+расч[её]т\w*"
    r"|методическ\w*\s+(?:указани[яй]|пособи[ея])"
    r"|пояснительн\w*\s+записк\w*\s+к\s+(?:курсов\w*\s+(?:работ\w*|проекту)|проекту|лр|дз)"
    r"|вариант\s+по\s+списку\s+группы(?:\s*:\s*\d+)?"
    r"|описание\s+изображения\s*\(deepseek\s+vision\)"
    r"|лаба"
    r"|практик\w*"
    r"|документ\w*"
    r"|материал\w*"
    r"|файл"
    r"|реферат"
    r"|домашн\w*\s+задани\w*"
    r"|кп|лр|дз|ргр"
    r"|без\s+названия"
    r"|new[_\s]subject|titlepage|add\s+your\s+files"
    r"|untitled|document|documento|doc|file|new\s+document"
    r"|img|image|photo|picture|scan|dsc"
    r")(?:\s*(?:\(\s*)?(?:№|#|-|_|\.|v)?\s*\d{1,3}\s*\)?)?(?:\s*v\d{1,2})?"
    r"|отч[её]т\s+по\s+лабораторн\w*\s+работ\w*)$",
    re.IGNORECASE,
)

TECH_NAME_RE = re.compile(
    r"^(?:"
    r"(?:scan|img|image|dsc|photo|picture|doc|document|file|lab|lr|pr|kp|kr|dz|variant|v|report)"
    r"[\s_\-.]*(?:\d{1,3}|[а-яa-z])?"
    r"(?:[\s_\-.]+(?:v|ver|version|final|copy|prez|kp|chm|report|копия|итог)?\d{0,3})?"
    r"|titlepage|untitled|presentation|add\s+your\s+files|getting\s+started"
    r"|license|eula|readme|main|test\s+results|data\s+analysis"
    r"|raport\s+\w+(?:\s+\w+)?|nm\s+lab\s*\d*|dz\s*№?\s*\d+.*"
    r"|stage\s+[a-z]\s+(?:report|test\s+results)"
    r")\s*(?:\(\d{1,2}\))?$",
    re.IGNORECASE,
)

_ENGLISH_STUB_RE = re.compile(
    r"(?:^|[\s:;/\-–—(])(?:"
    r"titlepage|untitled|presentation|add\s+your\s+files|getting\s+started"
    r"|license|eula|readme|test\s+results|data\s+analysis|new[_\s]subject"
    r"|описание\s+изображения\s*\(deepseek\s+vision\)"
    r")(?:$|[\s:;/\-–—)\d])"
    r"|\bmain$|\breport\s+\d+$",
    re.IGNORECASE,
)

_CHAT_PHRASE_RE = re.compile(
    r"(?i)(?:^|\s)(?:у\s+меня\s+вот|народ,|что\s+думаете|подскажите|кто\s+(?:то\s+)?делал"
    r"|надеюсь\s+никого|открываем\s+набор|уже\s+завтра\s+состоится"
    r"|а\s+это\s+математическ|вроде\s+не\s+самые|пока\s+так,|типо\s+|скиньте"
    r"|кидаю\s+образец|забыл\s+кое\s+что"
    r"|котик[иа]\b|ребят[аы]?\b|делюсь\b|сделал[аи]?\s+вам\b|скидыва[юем]\b"
    r"|держит[еь]\b|ловит[еь]\b|привет\s+всем\b|отправляю\b|прикрепляю\b"
    r"|наш[её]л\s+вам\b|нашла\s+вам\b|решил[аи]?\s+вам\b|смотрите\b|берите\b)"
    r"|^(?:сделал[аи]?|решил[аи]?|наш[её]л|нашла|скинул[аи]?|кинул[аи]?|делюсь|держите|ловите)\b",
)

_LOWER_START_KEEP_RE = re.compile(
    r"^(?:c\+\+|c#|iOS|macOS|pH|e\.g\.|i\.e\.|sin|cos|tan|ctg|exp|lim|ln|log|[a-z]\s*\()",
)

_IT_TECH_WHITELIST: frozenset[str] = frozenset(
    {
        "python", "java", "kotlin", "scala", "rust", "golang", "go", "php", "ruby",
        "perl", "swift", "c", "cpp", "sql", "nosql", "opencv", "mpi", "openmp",
        "cuda", "docker", "kubernetes", "linux", "ubuntu", "debian", "windows",
        "macos", "ios", "android", "git", "github", "gitlab", "bitbucket",
        "html", "html5", "css", "css3", "js", "ts", "javascript", "typescript",
        "react", "vue", "angular", "vite", "node", "nodejs", "fastapi", "django",
        "flask", "pytorch", "tensorflow", "keras", "numpy", "scipy", "pandas",
        "matplotlib", "sklearn", "latex", "tex", "matlab", "mathcad", "autocad",
        "solidworks", "ansys", "kompas", "excel", "word", "powerpoint", "postgres",
        "postgresql", "mysql", "sqlite", "redis", "mongodb", "clickhouse",
        "rabbitmq", "nginx", "caddy", "http", "https", "rest", "api", "json",
        "xml", "yaml", "csv", "svg", "pdf", "docx", "xlsx", "pptx", "utf",
        "ascii", "tcp", "udp", "ip", "dns", "ssh", "tls", "ssl", "aes", "rsa",
        "sha", "md5", "crc", "oop", "uml", "gui", "cli", "ide", "fsm", "fft",
        "pid", "cpu", "gpu", "ram", "ssd", "cmake", "gcc", "clang", "llvm",
        "stl", "boost", "qt", "ros", "vhdl", "verilog", "fpga", "stm32",
        "arduino", "esp32", "plc", "scada", "cad", "cam", "cae", "cfd", "fem",
        "simulink", "labview", "deepseek", "opengl", "directx", "websocket",
        "graphql", "devops", "vscode", "pycharm", "nextjs", "english", "ai", "ml",
    }
)

_LATIN_CAMEL_WHITELIST: frozenset[str] = frozenset(
    {
        "javascript", "typescript", "postgresql", "pytorch", "opencv", "fastapi",
        "latex", "github", "gitlab", "ios", "macos", "devops", "sqlite", "numpy",
        "scipy", "pandas", "deepseek", "powerpoint", "mathcad", "solidworks",
        "autocad", "tensorflow", "pycharm", "vscode", "nextjs", "graphql",
        "clickhouse", "rabbitmq", "mysql", "mongodb", "opengl", "openmp",
        "directx", "websocket", "youtube", "libreoffice", "openoffice",
        "matplotlib", "langchain", "huggingface", "chatgpt", "openai",
    }
)

_CYR_CAMEL_RE = re.compile(r"[а-яё][А-ЯЁ]")
_LAT_CAMEL_RE = re.compile(r"\b([A-Za-z]*[a-z][A-Z][A-Za-z]*)\b")
_GLUED_DUP_WORD_RE = re.compile(r"([А-ЯЁ][а-яё]{3,})\1\b", re.IGNORECASE)

NOISE_MARKERS: tuple[str, ...] = (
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

CODE_MARKERS: tuple[str, ...] = (
    "$", ">", "{", "}", ";", "~/", "console", "@", "::", "()", "gcc", "makefile",
)

TITLE_PATTERNS: tuple[re.Pattern[str], ...] = tuple(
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

GENERIC_DISCIPLINES: frozenset[str] = frozenset(
    {"другое", "общее", "прочее", "new subject", "new_subject", "none", "null"}
)

SILENT_FORMATS: frozenset[str] = frozenset({"MD", "TXT", "TEX", "IPYNB"})

_URL_RE = re.compile(r"(?:https?://|www\.)\S+", re.IGNORECASE)
_EMAIL_RE = re.compile(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}")
_PHONE_RE = re.compile(
    r"(?<!\d)(?:\+7|8)[\s\-().]*\d{3}[\s\-().]*\d{3}[\s\-]*\d{2}[\s\-]*\d{2}(?!\d)"
)
_CONTACT_RE = re.compile(r"(?:https?://)?(?:t\.me|vk\.com|github\.com)/\S+", re.IGNORECASE)
_POSITION_START_RE = re.compile(
    r"^(?:доцент|профессор|ассистент|заведующий|студент(?:ка)?|преподаватель"
    r"|кафедра|кафедры|факультет|институт|университет)\b",
    re.IGNORECASE,
)
_INT_RE = re.compile(r"[+-]?\d+")
