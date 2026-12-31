"""Константы и паттерны адаптера GitHub МАИ (W5-02 / P2-02)."""
from __future__ import annotations

import os
import re

GITHUB_API = "https://api.github.com"

RAW_BASE = "https://raw.githubusercontent.com"

GITHUB_ALLOWED_HOSTS = frozenset(
    {
        "github.com",
        "api.github.com",
        "raw.githubusercontent.com",
        "codeload.github.com",
        "objects.githubusercontent.com",
        "media.githubusercontent.com",
        "release-assets.githubusercontent.com",
    }
)

GITHUB_AUTH_HOSTS = frozenset({"api.github.com", "github.com"})

GITHUB_MAX_REDIRECTS = 5

GITHUB_REDIRECT_STATUSES = {301, 302, 303, 307, 308}

DEFAULT_SEED_REPOS: tuple[str, ...] = (
    # базовые (проверены в Фазе 6)
    "vitosotdihaet/mai-labs",              # → mai-fundinf-labs (GitHub редиректит)
    "vitosotdihaet/mai-oop-labs",
    "tutkarma/mai_study",
    "gosha20777/MAI",
    "mr8bit/ml_lecture",
    # найдены поиском GitHub API (Фаза 6.1): реальные МАИ-репы с лабами/конспектами
    "denfad/LabsMAI",                       # 27 МБ, лабы разных кафедр
    "Esillicher/MAI-projects",              # 17 МБ, проекты/курсовые
    "DVDemon/mai_oop_examples_public",      # 47 МБ, примеры ООП
    "DVDemon/mai_oop",                      # 41 МБ, ООП: лабы/лекции
    "calculation-methods/M8O-408B-20",      # 86 МБ, расчётные работы М8О
    "calculation-methods/M8O-409B-20",      # 24 МБ, расчётные работы М8О
    "Diwan1337/MAI-M8O-110BV",              # 59 МБ, М8О-110БВ
    "C4be/MAI-M8O-109CB-BD-2024-2025",      # 3.6 МБ, БД/М8О
    "andreysk0304/sem2_mai_python_labs",    # лабы Python
    "andreysk0304/ipr_labs_mai_2026",       # ИПР лабы
    "MilenaFugutova/Python-MAI",            # Python-практикум МАИ
    "zggff/MAI_OS",                         # операционные системы
    "Lidne/BigDataConspects",               # конспекты BigData
)

_THEMATIC_QUERIES: tuple[str, ...] = (
    '"МАИ" конспекты',
    '"МАИ" билеты',
    '"МАИ" лекции',
    '"МАИ" методичка',
    '"МАИ" экзамен',
    '"МАИ" коллоквиум',
    '"Московский авиационный" конспект',
    "mai.ru lectures",
    "mai university notes",
    "mai_labs",
    "mai-study",
    "mai-materials",
    "mai oop",
    "MAI M8O",
    "mai-labs",
)

_GROUP_CODE_QUERIES: tuple[str, ...] = tuple(
    [f"М{n}О" for n in range(1, 11)]
    + [f"M{n}O" for n in range(1, 10)]
    + ["М8О-", "М3О-", "М4О-", "М6О-", "М1О-", "М2О-", "М5О-", "М7О-", "М9О-", "М10О-"]
)

DEFAULT_SEARCH_QUERIES: tuple[str, ...] = _THEMATIC_QUERIES + _GROUP_CODE_QUERIES

ALLOWED_EXT: tuple[str, ...] = (
    ".pdf", ".docx", ".doc", ".pptx", ".md", ".tex", ".txt", ".djvu", ".ipynb", ".zip", ".7z",
)

ARCHIVE_EXTS: frozenset[str] = frozenset({".zip", ".7z"})

CODE_EXTS: frozenset[str] = frozenset(
    {
        ".py", ".cpp", ".c", ".h", ".hpp", ".java", ".go", ".rs", ".sql", ".m",
        ".ts", ".tsx", ".js", ".jsx", ".kt", ".cs", ".sh",
    }
)

MIN_FILE_BYTES = 500

MAX_FILE_BYTES = 100 * 1024 * 1024

MIN_REPO_SIZE_KB = 30

FILES_PER_REPO_PER_RUN = 80

RAW_FILE_FETCH_DELAY = 0.15

#: Обратная совместимость имени константы; жёсткий потолок на размер репо снят.
MAX_FILES_PER_REPO = FILES_PER_REPO_PER_RUN

SEARCH_CURSOR_KEY = "github_search_cursor"

MIN_TEXT_CHARS = 400

MIN_BINARY_TEXT_CHARS = 300

README_MIN_CHARS = 1_500

DEFAULT_MAX_REPOS = 60

DEFAULT_MAX_FILES = 200

DEFAULT_MAX_PER_REPO = 80

CHECKPOINT_PATH = os.getenv("SCRAPER_GH_CHECKPOINT", "/tmp/github_mai_sync_checkpoint.json")

CACHE_PATH = os.getenv("SCRAPER_GH_CACHE", "/tmp/github_mai_cache.json")

CACHE_TTL_HOURS = float(os.getenv("SCRAPER_GH_CACHE_TTL_HOURS", "72"))

NEUTRAL_CLASSIFY_URL = "https://student-archive.example/{}"

SKIP_DIR_PARTS = frozenset(
    {
        "node_modules",
        ".github",
        ".git",
        ".idea",
        ".vscode",
        "__pycache__",
        "venv",
        ".venv",
        "site-packages",
        "dist",
        "build",
        # Пакет D: мусорные директории (сборки/зависимости) — игнорируем жёстко.
        "target",
        "vendor",
        "out",
        "obj",
        "bin",
        "coverage",
        "cmake-build-debug",
        "cmake-build-release",
        "tests",
        "test",
        "logs",
        "log",
        "doxygen",
        "htmlcov",
        ".pytest_cache",
        ".mypy_cache",
    }
)

SKIP_FILENAMES = frozenset(
    {
        "license",
        "license.md",
        "license.txt",
        "code_of_conduct.md",
        "contributing.md",
        "changelog.md",
        "security.md",
        "readme.md",
        "readme.txt",
        "cmakelists.txt",
        "makefile",
        "package-lock.json",
        "package.json",
        "requirements.txt",
        "dockerfile",
        "resume.pdf",
        "resume.docx",
        "cv.pdf",
        "cv.docx",
        "резюме.pdf",
        "titlepage.tex",
        "titul.tex",
        "titul.pdf",
        "titul.docx",
        "titulnik.tex",
        "titulnik.pdf",
        "titulnik.docx",
    }
)

SKIP_PATH_MARKERS = (
    "doxygen",
    "doxyfile",
    "htmlcov",
    "coverage/",
    "/_build/html/",
    "/site/",
    "generated/",
    "/resume/",
    "/резюме/",
)

IMAGE_SUFFIXES = (
    ".png", ".jpg", ".jpeg", ".gif", ".bmp", ".webp", ".tif", ".tiff", ".ico", ".svg",
)

SKIP_SUFFIXES = (".min.js", ".map", ".lock", ".log")

_STRONG_MAI_RE = re.compile(
    r"(?:московск\w*\s+авиационн|mai\.ru|moscow[\s_\-]*aviation[\s_\-]*institute)",
    re.IGNORECASE,
)

_GROUP_CODE_RE = re.compile(
    r"(?<![0-9A-Za-zА-Яа-яЁё])[МMТT]\s*\d{1,2}\s*[ОOо0]\s*[-–—_ ]\s*\d{1,3}"
    r"(?:\s*[А-ЯЁA-Zа-яё]{1,3})?(?:\s*[-–—_ ]\s*\d{2})?",
    re.IGNORECASE,
)

_STRONG_SLUG_RE = re.compile(
    r"(?:labs?mai|maistudy|mailabs|maioop|maiprojects|maimaterials|maiconspects"
    r"|python[-_]?mai|mai[-_](?:labs?|oop|study|materials|notes|fundinf|projects)"
    r"|mai-fundinf)",
    re.IGNORECASE,
)

_WEAK_MAI_RE = re.compile(r"(?<![0-9A-Za-zА-Яа-яЁё])(?:mai|маи)(?![0-9A-Za-zА-Яа-яЁё])", re.IGNORECASE)

_EDU_MARKER_RE = re.compile(
    r"(?:лаборатор|лаб\w*\b|конспект|лекц|методич|курсов|семестр|экзамен|билет|шпор"
    r"|ргр|типов\w*\s*расч|study|labs?\b|notes\b|university|institute|univer\b)",
    re.IGNORECASE,
)

_FALSE_POSITIVE_RE = re.compile(
    r"(?:mainloop|mailgen|mail[-_]?bot|gmail|maimai|maize|maidcafe|maison|mailgun)",
    re.IGNORECASE,
)

_NON_EDU_REPO_RE = re.compile(
    r"(?:^|[^a-zа-я])(?:blog|admin|bot|website|site|game|parser|dashboard|attender"
    r"|calculator|sdk|sample|template|test|demo)(?:[^a-zа-я]|$)",
    re.IGNORECASE,
)

_CYRILLIC_RE = re.compile(r"[А-Яа-яЁё]")

_TEACHER_LABEL_RE = re.compile(
    r"^[ \t]*(?:проверил(?:а|и)?|преподаватель|научный\s+руководитель|руководитель"
    r"|рецензент|консультант)\s*[:\-–—]\s*(.+)$",
    re.IGNORECASE | re.MULTILINE,
)

_A_NS = "http://schemas.openxmlformats.org/drawingml/2006/main"

_TECHNICAL_STEM_RE = re.compile(
    r"^(?:"
    r"tickets?|lectures?|lections?|lec[\s_\-]*\d+|labs?|lab[\s_\-]*\d+|notes?|seminars?|exams?"
    r"|homework|hw|tasks?|variants?|questions?|answers?|report|titlepage|titul(?:nik)?"
    r"|[a-z]{1,7}"                              # proto, oop, main, report…
    r"|[a-z]{2,6}(?:\s+\d{2,4}){2,}"            # OOP 2024 01 02
    r")$",
    re.IGNORECASE,
)

_TITUL_STEM_RE = re.compile(
    r"^(?:titlepage|titul(?:nik)?|титул(?:ьник)?)$",
    re.IGNORECASE,
)

_GITLAB_TEMPLATE_RE = re.compile(
    r"(?:to\s+make\s+it\s+easy\s+for\s+you\s+to\s+get\s+started\s+with\s+gitlab"
    r"|add\s+your\s+files[\s\S]{0,600}integrate\s+with\s+your\s+tools)",
    re.IGNORECASE,
)

_ADD_YOUR_FILES_RE = re.compile(r"\badd\s+your\s+files\b", re.IGNORECASE)

_PLAIN_TEXT_EXTS = frozenset({".md", ".txt"})
