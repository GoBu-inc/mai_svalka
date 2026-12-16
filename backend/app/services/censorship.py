"""Единый модуль цензуры и контент-модерации (Пакет C, Фаза 25).

Чистый стандартный Python (без БД, сети, ML и платных API): одинаково
используется в `backend` и в лёгком `scraper` (копия
`scraper/scraper/censorship.py`, т.к. scraper не может импортировать backend).

Категории:
* `hard_block` — нулевая терпимость: 18+/NSFW, наркотики, экстремизм/терроризм,
  призывы к насилию/суициду, угрозы/доксинг, казино/ставки, крипто-скам,
  реклама-спам;
* `profanity` — обсценная лексика (русская + базовая английская);
* `spam_links` — подозрительные внешние ссылки (сокращатели, рефералки,
  инвайты Telegram-каналов).

Анти-обход (нормализация): гомоглифы латиница↔кириллица
(`a/а`, `e/е`, `o/о`, `p/р`, `c/с`, `x/х`, `y/у`, `k/к`), цифры-заменители
(`0→о`, `3→з`, `4→ч`, `6→б` в смешанных токенах), растягивание букв
(`бллляяя`) и разделители между буквами (`х.у.й`, `х у й`).

Защита от ложных срабатываний: корни требуют границы слова
(`(?<![а-я])`), поэтому обычные слова вроде «употреблять», «оскорблять»,
«хлеб», «ребёнок», «бляшка», «мандарин», «сукно», «анализ», «педикюр»,
«наркоз», «секстант» не срабатывают (покрыто тестами).
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

ACTION_ALLOW = "allow"
ACTION_MASK = "mask"
ACTION_PENDING = "pending"
ACTION_REJECT = "reject"

MASK_TOKEN = "[***]"

HARD_CATEGORY = "hard_block"
PROFANITY_CATEGORY = "profanity"
SPAM_LINKS_CATEGORY = "spam_links"

REJECT_MESSAGE = (
    "Текст отклонён: обнаружен запрещённый контент или нецензурная лексика. "
    "Пожалуйста, переформулируйте без оскорблений и запрещённых тем."
)
PENDING_MESSAGE = (
    "Текст отправлен на модерацию: в нём найдены подозрительные внешние ссылки. "
    "Он станет виден после проверки администратором."
)

_ACTION_RANK = {
    ACTION_ALLOW: 0,
    ACTION_MASK: 1,
    ACTION_PENDING: 2,
    ACTION_REJECT: 3,
}


@dataclass(frozen=True)
class Match:
    """Одно срабатывание правила (координаты — в исходном тексте)."""

    category: str
    subcategory: str
    rule: str
    fragment: str
    start: int
    end: int


@dataclass
class CensorshipResult:
    """Структурированный результат проверки текста."""

    action: str
    categories: list[str] = field(default_factory=list)
    matches: list[Match] = field(default_factory=list)
    cleaned_text: str = ""
    message: str = ""

    @property
    def allowed(self) -> bool:
        return self.action == ACTION_ALLOW

    @property
    def rejected(self) -> bool:
        return self.action == ACTION_REJECT

    @property
    def hard_blocked(self) -> bool:
        return HARD_CATEGORY in self.categories

    def as_dict(self) -> dict:
        return {
            "action": self.action,
            "categories": list(self.categories),
            "matches": [
                {
                    "category": item.category,
                    "subcategory": item.subcategory,
                    "rule": item.rule,
                    "fragment": item.fragment,
                    "start": item.start,
                    "end": item.end,
                }
                for item in self.matches
            ],
            "cleaned_text": self.cleaned_text,
            "message": self.message,
        }


# --- Нормализация ------------------------------------------------------------

_HOMOGLYPHS = str.maketrans(
    {
        "a": "а",
        "e": "е",
        "o": "о",
        "p": "р",
        "c": "с",
        "x": "х",
        "y": "у",
        "k": "к",
        "u": "и",
    }
)
_LEET = str.maketrans({"0": "о", "3": "з", "4": "ч", "6": "б"})
_TOKEN_RE = re.compile(r"[0-9a-zа-яё]+")


def _lower(text: object) -> str:
    return str(text or "").lower().replace("ё", "е")


def normalize_cyrillic(text: object) -> str:
    """Lower + гомоглифы латиница→кириллица + leet-цифры в смешанных токенах.

    Длина строки сохраняется 1:1, поэтому координаты совпадений годятся для
    маскирования исходного текста.
    """
    value = _lower(text).translate(_HOMOGLYPHS)

    def _fix_token(match: re.Match[str]) -> str:
        token = match.group(0)
        if any(ch.isalpha() for ch in token) and any(ch in "0364" for ch in token):
            return token.translate(_LEET)
        return token

    return _TOKEN_RE.sub(_fix_token, value)


def normalize_latin(text: object) -> str:
    """Нижний регистр без замены букв — для английских корней."""
    return _lower(text)


#: Разделители, которые могут вставлять между буквами слова.
_SEP = r"[\s._*\-–—]{0,2}"


def _fuzzy(word: str) -> str:
    """Толерантный к растягиванию/разделителям шаблон слова (`бллляяя`)."""
    return _SEP.join(re.escape(ch) + "+" for ch in word)


# --- Правила мата -------------------------------------------------------------

_PROF_RU_PATTERNS: tuple[tuple[str, str], ...] = (
    (
        "ru_hu",
        r"(?<![а-яa-z])(?:за|на|по|о|в|с|у|вы|до|от|под|при|про|раз|рас|пере|недо|из|об)?"
        r"х+" + _SEP + r"у+(?:" + _SEP + r"й+|" + _SEP + r"[яеёи])[а-я]*",
    ),
    (
        "ru_pizd",
        r"(?<![а-яa-z])(?:рас|раз|за|на|по|вы|до|от|под|при|про|пере|у|с|о|ис|из)?"
        + _fuzzy("пизд") + r"[а-я]*",
    ),
    (
        "ru_blya",
        r"(?<![а-яa-z])" + _fuzzy("бля")
        + r"(?:" + _SEP + r"т+" + _SEP + r"ь?|" + _SEP + r"д+[а-я]*)?(?![а-я])",
    ),
    ("ru_eb_start", r"(?<![а-яa-z])е+б+[а-я]+"),
    (
        "ru_eb_prefix",
        r"(?<![а-яa-z])(?:за|на|вы|до|отъ|подъ|про|разъ|по|пере|взъ|съ"
        r"|объ|изъ|недо|при|рас|от|под|раз|об|из)е+б+[а-я]+",
    ),
    ("ru_eb_u", r"(?<![а-яa-z])у+е+б+[а-я]+"),
    (
        "ru_dolboeb",
        r"(?<![а-яa-z])д+о+л+б+(?:о+" + _SEP + r"е+б+[а-я]*|а+" + _SEP
        + r"е+б+[а-я]*|о+" + _SEP + r"й+о+б+[а-я]*|а+н+[а-я]*)",
    ),
    (
        "ru_suka",
        r"(?<![а-яa-z])" + _fuzzy("сук") + r"(?:а|и|у|е|ой|ам|ами|ах)(?![а-я])",
    ),
    ("ru_suchka", r"(?<![а-яa-z])с+у+ч+к+(?:а|и|у|е)(?![а-я])"),
    (
        "ru_mudak",
        r"(?<![а-яa-z])м+у+д+(?:а+к+[а-я]*|а+ч+[а-я]*|и+л+[а-я]*|о+з+в+о+н+[а-я]*)",
    ),
    (
        "ru_pidor",
        r"(?<![а-яa-z])п+и+д+(?:о+р+[а-я]*|а+р+[а-я]*|р+[а-я]*|е+р+[а-я]*)",
    ),
    ("ru_govno", r"(?<![а-яa-z])г+о+в+н+[а-я]*"),
    ("ru_mraz", r"(?<![а-яa-z])м+р+а+з+(?:ь|и|ей|ота|ам|ами)(?![а-я])"),
    ("ru_tvar", r"(?<![а-яa-z])т+в+а+р+(?:ь|и|ей|ям|ями|ью)(?![а-я])"),
    ("ru_shlyukha", r"(?<![а-яa-z])ш+л+ю+х+[а-я]*"),
    ("ru_gandon", r"(?<![а-яa-z])г+а+н+д+о+н+[а-я]*"),
    ("ru_ublyudok", r"(?<![а-яa-z])у+б+л+ю+д+[а-я]*"),
    ("ru_chmo", r"(?<![а-яa-z])ч+м+о+(?![а-я])"),
    ("ru_svoloch", r"(?<![а-яa-z])с+в+о+л+о+ч+[а-я]*"),
    ("ru_zalupa", r"(?<![а-яa-z])з+а+л+у+п+[а-я]*"),
)

_PROF_EN_WORDS: tuple[str, ...] = (
    "fuck", "fucking", "fucker", "fucked", "motherfucker", "shit", "shitty",
    "bullshit", "bitch", "bitches", "asshole", "bastard", "whore", "slut",
    "cunt", "nigger", "faggot", "dickhead", "dick", "pussy",
)

_PROF_EN_PATTERNS: tuple[tuple[str, str], ...] = tuple(
    (f"en_{word}", r"(?<![a-z])" + _fuzzy(word) + r"(?![a-z])")
    for word in _PROF_EN_WORDS
)

# --- Правила жёсткого блока: 18+/NSFW и наркотики ----------------------------

_HARD_PATTERNS_A: tuple[tuple[str, str, str], ...] = (
    ("nsfw", "ru_porno", r"(?<![а-яa-z])п+о+р+н+[а-я]*"),
    (
        "nsfw",
        "en_porn",
        r"(?<![a-z])(?:porn[a-z]*|pornhub|xvideos|xnxx|brazzers|onlyfans|xhamster|redtube)(?![a-z])",
    ),
    (
        "nsfw",
        "ru_sex_context",
        r"(?<![а-яa-z])(?:с+е+к+с+|и+н+т+и+м+)[\s\-]+"
        r"(?:в+и+д+е+о+|ф+о+т+о+|у+с+л+у+г+[а-я]*|з+н+а+к+о+м+с+т+в+[а-я]*"
        r"|ч+а+т+|с+а+й+т+|з+а+\s+д+е+н+ь+г+и+|и+г+р+у+ш+к+[а-я]*"
        r"|п+о\s+т+е+л+е+ф+о+н+у+|о+н+л+а+й+н+)",
    ),
    ("nsfw", "ru_erotika", r"(?<![а-яa-z])э+р+о+т+и+к+[а-я]*"),
    ("nsfw", "ru_intim", r"(?<![а-яa-z])и+н+т+и+м+" + _SEP + r"у+с+л+у+г+[а-я]*"),
    ("nsfw", "ru_prostitutki", r"(?<![а-яa-z])п+р+о+с+т+и+т+у+т+[а-я]*"),
    ("nsfw", "ru_nudes", r"(?<![а-яa-z])н+ю+д+с+[а-я]*"),
    ("nsfw", "ru_hentai", r"(?<![а-яa-z])х+е+н+т+а+й+[а-я]*"),
    ("nsfw", "ru_minet", r"(?<![а-яa-z])м+и+н+е+т+(?![а-я])"),
    ("nsfw", "ru_bdsm", r"(?<![а-яa-z])б+д+с+м+[а-я]*"),
    ("nsfw", "ru_masturb", r"(?<![а-яa-z])м+а+с+т+у+р+б+[а-я]*"),
    ("nsfw", "ru_droch", r"(?<![а-яa-z])д+р+о+ч+[а-я]*"),
    ("nsfw", "ru_anal", r"(?<![а-яa-z])а+н+а+л+(?:ь+н+[а-я]*)?(?![а-я])"),
    ("nsfw", "ru_webcam", r"(?<![а-яa-z])в+е+б+к+а+м+[а-я]*"),
    ("nsfw", "en_webcam", r"(?<![a-z])webcam(?![a-z])"),
    (
        "nsfw",
        "ru_18plus_context",
        r"(?<!\d)18\+[\s\S]{0,40}(?:контент|видео|сайт|канал|фото|порно|секс|ссылка|перейти|взросл)",
    ),
    ("nsfw", "ru_18plus_standalone", r"(?<!\d)18\+(?=\s*(?:$|[.,!?;:)\]»\"']))"),
    # --- наркотики ------------------------------------------------------------
    ("drugs", "ru_narkotiki", r"(?<![а-яa-z])н+а+р+к+о+(?:т|м|с|б|д)[а-я]*"),
    ("drugs", "ru_mefedron", r"(?<![а-яa-z])м+е+ф+е+д+р+о+н+[а-я]*"),
    (
        "drugs",
        "ru_geroin",
        r"(?<![а-яa-z])г+е+р+о+и+н+(?:овый|а|у|ом|е)?(?![а-я])",
    ),
    ("drugs", "ru_kokain", r"(?<![а-яa-z])к+о+к+а+и+н+[а-я]*"),
    ("drugs", "ru_marihuana", r"(?<![а-яa-z])м+а+р+и+х+у+а+н+[а-я]*"),
    ("drugs", "ru_kannabis", r"(?<![а-яa-z])к+а+н+н+а+б+и+с+[а-я]*"),
    ("drugs", "ru_gashish", r"(?<![а-яa-z])г+а+ш+и+ш+[а-я]*"),
    ("drugs", "ru_spays", r"(?<![а-яa-z])с+п+а+й+с+(?![а-я])"),
    ("drugs", "ru_amfetamin", r"(?<![а-яa-z])а+м+ф+е+т+а+м+и+н+[а-я]*"),
    ("drugs", "ru_metamfetamin", r"(?<![а-яa-z])м+е+т+а+м+ф+е+т+а+м+и+н+[а-я]*"),
    ("drugs", "ru_ekstazi", r"(?<![а-яa-z])э+к+с+т+а+з+и+(?![а-я])"),
    ("drugs", "ru_mdma", r"(?<![а-яa-z])м+д+м+а+(?![а-я])"),
    ("drugs", "ru_lsd", r"(?<![а-яa-z])л+с+д+(?![а-яa-z])"),
    ("drugs", "ru_psilocibin", r"(?<![а-яa-z])п+с+и+л+о+ц+и+б+[а-я]*"),
    (
        "drugs",
        "ru_zakladki_context",
        r"(?:з+а+к+л+а+д+к+[а-я]*[\s\S]{0,80}(?<![а-я])(?:нарк[а-я]*|мефедрон[а-я]*|героин[а-я]*"
        r"|кокаин[а-я]*|амфетамин[а-я]*|спайс[а-я]*|клад(?![а-я])|доставк[а-я]*|курьер[а-я]*"
        r"|24/7|тг(?![а-я])|телеграм[а-я]*|забрать)"
        r"|(?<![а-я])(?:нарк[а-я]*|мефедрон[а-я]*|героин[а-я]*|кокаин[а-я]*|амфетамин[а-я]*"
        r"|спайс[а-я]*|клад(?![а-я])|доставк[а-я]*|курьер[а-я]*|24/7|тг(?![а-я])"
        r"|телеграм[а-я]*)[\s\S]{0,80}з+а+к+л+а+д+к+)",
    ),
    (
        "drugs",
        "en_drugs",
        r"(?<![a-z])(?:cocaine|heroin|methamphetamine|amphetamine|marijuana|cannabis|mdma|mephedrone|psilocybin)(?![a-z])",
    ),
)

# --- Правила жёсткого блока: экстремизм, угрозы, казино/спам ----------------

_HARD_PATTERNS_B: tuple[tuple[str, str, str], ...] = (
    (
        "extremism",
        "ru_terror",
        r"(?<![а-яa-z])т+е+р+р+о+р+(?:и+з+м|и+с+т)[а-я]*",
    ),
    ("extremism", "ru_ekstremizm", r"(?<![а-яa-z])э+к+с+т+р+е+м+и+з+[а-я]*"),
    ("extremism", "ru_ekstremist", r"(?<![а-яa-z])э+к+с+т+р+е+м+и+с+т+[а-я]*"),
    ("extremism", "ru_dzhihad", r"(?<![а-яa-z])д+ж+и+х+а+д+[а-я]*"),
    ("extremism", "ru_shahid", r"(?<![а-яa-z])ш+а+х+и+д+[а-я]*"),
    ("extremism", "ru_terakt", r"(?<![а-яa-z])т+е+р+а+к+т+[а-я]*"),
    ("extremism", "ru_genocid", r"(?<![а-яa-z])г+е+н+о+ц+и+д+[а-я]*"),
    (
        "extremism",
        "en_extremism",
        r"(?<![a-z])(?:terroris[a-z]*|extremis[a-z]*|jihad[a-z]*|genocide)(?![a-z])",
    ),
    ("threats_doxxing", "ru_ubyu", r"(?<![а-яa-z])у+б+ь+ю+[а-я]*"),
    ("threats_doxxing", "ru_ubem", r"(?<![а-яa-z])у+б+ь+е+м+[а-я]*"),
    ("threats_doxxing", "ru_ubey", r"(?<![а-яa-z])у+б+е+й+(?:\s+с+е+б+я+)?(?![а-я])"),
    (
        "threats_doxxing",
        "ru_ubit_tebya",
        r"(?<![а-яa-z])у+б+и+т+ь+\s+(?:т+е+б+я+|в+а+с+|е+г+о+|е+е+|и+х+|в+с+е+х+)",
    ),
    ("threats_doxxing", "ru_zarezhv", r"(?<![а-яa-z])з+а+р+е+ж+у+(?![а-я])"),
    ("threats_doxxing", "ru_prikonchu", r"(?<![а-яa-z])п+р+и+к+о+н+ч+у+(?![а-я])"),
    (
        "threats_doxxing",
        "ru_suicid_call",
        r"(?:(?:п+р+и+з+ы+в+[а-я]*|п+р+и+з+ы+в+а+ю+)[^.!?]{0,30}с+у+и+ц+и+д+[а-я]*"
        r"|с+у+и+ц+и+д+[а-я]*\s+(?:и+г+р+[а-я]*|ч+е+л+л+е+н+д+ж+[а-я]*|м+а+р+а+ф+о+н+[а-я]*))",
    ),
    (
        "threats_doxxing",
        "ru_pokonchi",
        r"(?<![а-яa-z])п+о+к+о+н+ч+[а-я]*\s+с+\s+с+о+б+о+й",
    ),
    ("threats_doxxing", "ru_povesitsya", r"(?<![а-яa-z])п+о+в+е+с+ь+с+я+"),
    ("threats_doxxing", "ru_udavis", r"(?<![а-яa-z])у+д+а+в+и+с+ь+"),
    ("threats_doxxing", "ru_sprygni", r"(?<![а-яa-z])с+п+р+ы+г+н+и+"),
    ("threats_doxxing", "ru_rezh_veny", r"(?<![а-яa-z])р+е+ж+ь+\s+в+е+н+ы+"),
    ("threats_doxxing", "ru_vskroy_veny", r"(?<![а-яa-z])в+с+к+р+о+й+\s+в+е+н+ы+"),
    ("threats_doxxing", "ru_sdohni", r"(?<![а-яa-z])с+д+о+х+н+и+(?![а-я])"),
    ("threats_doxxing", "ru_dox", r"(?<![а-яa-z])д+о+к+с+(?:и+н+г+)?(?![а-яa-z])"),
    ("threats_doxxing", "ru_deanon", r"(?<![а-яa-z])д+е+а+н+о+н+[а-я]*"),
    (
        "threats_doxxing",
        "ru_solyu_dannye",
        r"(?<![а-яa-z])с+о+л+ь+ю+\s+(?:д+а+н+н+ы+е|а+д+р+е+с|п+а+с+п+о+р+т)",
    ),
    (
        "threats_doxxing",
        "en_threats",
        r"(?<![a-z])(?:kill\s+you|i\s+will\s+kill|kill\s+yourself|suicide|doxx?ing)(?![a-z])",
    ),
    ("gambling_spam", "ru_kazino", r"(?<![а-яa-z])к+а+з+и+н+о+(?![а-яa-z])"),
    ("gambling_spam", "en_casino", r"(?<![a-z])casino(?![a-z])"),
    ("gambling_spam", "ru_bukmeker", r"(?<![а-яa-z])б+у+к+м+е+к+е+р+[а-я]*"),
    ("gambling_spam", "ru_betting", r"(?<![а-яa-z])б+е+т+т+и+н+г+[а-я]*"),
    (
        "gambling_spam",
        "brands",
        r"(?<![а-яa-z])(?:1xbet|1win|1вин|vavada|joycasino|pin-?up|пинап|mostbet|betwinner"
        r"|melbet|parimatch|pokerdom|fonbet|фонбет)(?![а-яa-z])",
    ),
    (
        "gambling_spam",
        "ru_stavki_sport",
        r"(?<![а-яa-z])с+т+а+в+к+и+\s+н+а+\s+с+п+о+р+т+",
    ),
    ("gambling_spam", "ru_frispin", r"(?<![а-яa-z])ф+р+и+с+п+и+н+[а-я]*"),
    ("gambling_spam", "ru_promokod", r"(?<![а-яa-z])п+р+о+м+о+к+о+д+[а-я]*"),
    (
        "gambling_spam",
        "ru_igrovye_avtomaty",
        r"(?<![а-яa-z])и+г+р+о+в+ы+е?\s+а+в+т+о+м+а+т+[а-я]*",
    ),
    (
        "gambling_spam",
        "crypto_scam",
        r"(?:крипт[а-я]*|биткоин[а-я]*|btc|usdt)[^.!?]{0,30}(?:памп|удво|x100|x50|сигнал[а-я]*\s+для|"
        r"быстр[а-я]*\s+заработ|без\s+вложений|гарантированн)"
        r"|(?:памп|удвоение\s+депозита|быстрый\s+заработ[а-я]*|заработок\s+от\s+\d+|без\s+вложений"
        r"|гарантированн[а-я]*\s+(?:доход|прибыл|заработ)|сигналы\s+для\s+трейдеров)",
    ),
    (
        "gambling_spam",
        "ru_rozygrysh",
        r"(?<![а-яa-z])р+о+з+ы+г+р+ы+ш+[а-я]*\s+п+р+и+з+[а-я]*",
    ),
    (
        "gambling_spam",
        "ru_nakrutka",
        r"(?<![а-яa-z])н+а+к+р+у+т+к+[а-я]*\s+(?:п+о+д+п+и+с+ч+и+к|л+а+й+к|п+р+о+с+м+о+т+р|г+о+л+о+с)",
    ),
    ("gambling_spam", "ru_pishi_v_ls", r"(?<![а-яa-z])п+и+ш+и+(?:те)?\s+в\s+л+с"),
    (
        "gambling_spam",
        "ru_podpishis",
        r"(?<![а-яa-z])п+о+д+п+и+ш+и+(?:те)?сь\s+н+а\s+к+а+н+а+л",
    ),
    (
        "gambling_spam",
        "ru_podpiska_kanal",
        r"(?<![а-яa-z])п+о+д+п+и+с+к+а+\s+н+а\s+к+а+н+а+л",
    ),
    (
        "gambling_spam",
        "ru_perehodi_ssylka",
        r"(?<![а-яa-z])п+е+р+е+х+о+д+и+(?:те)?\s+п+о\s+с+с+ы+л+к+е",
    ),
    ("gambling_spam", "ru_nashi_menedzhery", r"(?<![а-яa-z])н+а+ш+и\s+м+е+н+е+д+ж+е+р+ы"),
    ("gambling_spam", "ru_shema_zarabotka", r"(?<![а-яa-z])с+х+е+м+а+\s+з+а+р+а+б+о+т+к+а+"),
    ("gambling_spam", "ru_erid", r"(?<![а-яa-z])е+р+и+д+(?![а-яa-z])"),
)

# --- Подозрительные ссылки ----------------------------------------------------

_URL_RE = re.compile(r"(?:https?://|www\.)[^\s<>'\"()\[\]]{1,500}", re.IGNORECASE)
_BARE_LINK_RE = re.compile(
    r"(?<![\w.\-/])(?:t\.me|telegram\.me|bit\.ly|tinyurl\.com|goo\.gl|is\.gd|cutt\.ly"
    r"|clck\.ru|vk\.cc|adf\.ly|u\.to|shorte\.st|rb\.gy|lc\.chat|t\.co|ow\.ly|tiny\.cc"
    r"|v\.gd|qps\.ru)/[^\s<>'\"()\[\]]{0,300}",
    re.IGNORECASE,
)
_REFERRAL_RE = re.compile(
    r"[?&](?:ref|ref_id|ref_code|referral|referrer|invite|invite_code|aff|aff_id"
    r"|partner|promo|promocode|utm_source|utm_campaign)=",
    re.IGNORECASE,
)
#: Домен без схемы (`site.ru/x?ref=42`): ловим, чтобы проверить хост/рефералку.
_BARE_DOMAIN_RE = re.compile(
    r"(?<![a-z0-9@./-])(?:[a-z0-9][a-z0-9-]{0,62}\.)+"
    r"(?:ru|com|net|org|io|me|cc|ly|gd|gl|to|su|xyz|info|site|online|app|dev|tv|co|biz|pro|shop)"
    r"(?:/[^\s<>'\"()\[\]]*)?",
    re.IGNORECASE,
)

_SHORTENER_HOSTS = frozenset(
    {
        "bit.ly", "tinyurl.com", "goo.gl", "is.gd", "cutt.ly", "clck.ru", "vk.cc",
        "adf.ly", "u.to", "shorte.st", "rb.gy", "lc.chat", "t.co", "ow.ly",
        "tiny.cc", "v.gd", "qps.ru", "b.link",
    }
)
_HARD_HOSTS: dict[str, tuple[str, ...]] = {
    "nsfw": (
        "pornhub.com", "xvideos.com", "xnxx.com", "brazzers.com", "onlyfans.com",
        "xhamster.com", "redtube.com", "porn.com",
    ),
    "gambling_spam": (
        "1xbet.com", "1win.com", "vavada.com", "joycasino.com", "mostbet.com",
        "betwinner.com", "melbet.com", "parimatch.com", "fonbet.com", "pokerdom.com",
        "pin-up.com", "pinup.com",
    ),
    "drugs": ("hydra.ru", "mega-darknet.com", "darknet-market.com"),
}


def _host_of(url: str) -> str:
    value = str(url or "").strip().lower()
    value = value.split("://", 1)[-1]
    value = value.split("/", 1)[0].split("?", 1)[0].split("#", 1)[0]
    value = value.split("@")[-1].split(":")[0]
    return value.strip(".")


def _hard_host_category(host: str) -> str | None:
    for category, domains in _HARD_HOSTS.items():
        for domain in domains:
            if host == domain or host.endswith("." + domain):
                return category
    return None


# --- Компиляция правил --------------------------------------------------------

_RULES: list[tuple[str, str, str, str, re.Pattern[str]]] = []


def _compile_rules() -> None:
    if _RULES:
        return
    for name, pattern in _PROF_RU_PATTERNS:
        _RULES.append(("cyr", PROFANITY_CATEGORY, "profanity", name, re.compile(pattern)))
    for name, pattern in _PROF_EN_PATTERNS:
        _RULES.append(("lat", PROFANITY_CATEGORY, "profanity", name, re.compile(pattern)))
    for subcategory, name, pattern in _HARD_PATTERNS_A + _HARD_PATTERNS_B:
        _RULES.append(("cyr", HARD_CATEGORY, subcategory, name, re.compile(pattern)))


def _scan_links(raw: str) -> list[Match]:
    matches: list[Match] = []
    seen: set[tuple[int, int]] = set()
    for pattern in (_URL_RE, _BARE_LINK_RE, _BARE_DOMAIN_RE):
        for found in pattern.finditer(raw):
            span = (found.start(), found.end())
            if span in seen:
                continue
            seen.add(span)
            url = found.group(0)
            host = _host_of(url)
            hard_category = _hard_host_category(host)
            if hard_category:
                matches.append(
                    Match(
                        category=HARD_CATEGORY,
                        subcategory=hard_category,
                        rule=f"link_hard:{host}",
                        fragment=url,
                        start=found.start(),
                        end=found.end(),
                    )
                )
                continue
            suspicious = False
            if host in _SHORTENER_HOSTS:
                suspicious = True
            elif _REFERRAL_RE.search(url):
                suspicious = True
            elif (
                (host in ("t.me", "telegram.me") or host.endswith(".t.me"))
                and "/" in url
            ):
                # Голое упоминание «t.me» без ссылки (частый текст в отзывах)
                # не считаем спамом — только реальные ссылки/инвайты.
                suspicious = True
            elif host.startswith("vk.cc") or "/invite" in url.lower():
                suspicious = True
            if suspicious:
                matches.append(
                    Match(
                        category=SPAM_LINKS_CATEGORY,
                        subcategory="suspicious_link",
                        rule=f"link:{host or 'url'}",
                        fragment=url,
                        start=found.start(),
                        end=found.end(),
                    )
                )
    return matches


def _scan(text: str) -> list[Match]:
    """Все совпадения правил (мат, жёсткий блок, подозрительные ссылки)."""
    _compile_rules()
    raw = str(text or "")
    views = (normalize_cyrillic(raw), normalize_latin(raw))
    matches: list[Match] = []
    seen: set[tuple[str, int, int, str]] = set()
    for _view_name, category, subcategory, name, pattern in _RULES:
        for view in views:
            for found in pattern.finditer(view):
                start, end = found.start(), found.end()
                if end <= start:
                    continue
                key = (category, start, end, name)
                if key in seen:
                    continue
                seen.add(key)
                matches.append(
                    Match(
                        category=category,
                        subcategory=subcategory,
                        rule=name,
                        fragment=raw[start:end],
                        start=start,
                        end=end,
                    )
                )
    matches.extend(_scan_links(raw))
    return matches


def _merge_spans(spans: list[tuple[int, int]]) -> list[tuple[int, int]]:
    merged: list[tuple[int, int]] = []
    for start, end in sorted(spans):
        if merged and start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], end))
        else:
            merged.append((start, end))
    return merged


def censor_mask(text: str) -> str:
    """Аккуратно заменяет мат на `[***]`, сохраняя остальной текст."""
    raw = str(text or "")
    if not raw.strip():
        return raw
    spans = [
        (item.start, item.end)
        for item in _scan(raw)
        if item.category == PROFANITY_CATEGORY
    ]
    if not spans:
        return raw
    pieces: list[str] = []
    position = 0
    for start, end in _merge_spans(spans):
        pieces.append(raw[position:start])
        pieces.append(MASK_TOKEN)
        position = end
    pieces.append(raw[position:])
    return "".join(pieces)


def _result(
    raw: str,
    matches: list[Match],
    *,
    mask_profanity: bool = False,
) -> CensorshipResult:
    categories: list[str] = []
    for item in matches:
        if item.category not in categories:
            categories.append(item.category)
    has_hard = HARD_CATEGORY in categories
    has_prof = PROFANITY_CATEGORY in categories
    has_links = SPAM_LINKS_CATEGORY in categories
    if has_hard:
        action = ACTION_REJECT
    elif has_prof:
        action = ACTION_MASK if mask_profanity else ACTION_REJECT
    elif has_links:
        action = ACTION_PENDING
    else:
        action = ACTION_ALLOW
    cleaned = censor_mask(raw) if has_prof else raw
    message = ""
    if action == ACTION_REJECT:
        message = REJECT_MESSAGE
    elif action == ACTION_PENDING:
        message = PENDING_MESSAGE
    return CensorshipResult(
        action=action,
        categories=categories,
        matches=matches,
        cleaned_text=cleaned,
        message=message,
    )


# --- Пакет F1: белый список учебных ссылок форума -----------------------------

#: Безопасные учебные/справочные домены: посты с НИМИ публикуются сразу.
SAFE_LINK_DOMAINS: tuple[str, ...] = (
    "mai.ru",
    "github.com",
    "gitlab.com",
    "disk.yandex.ru",
    "yadi.sk",
    "drive.google.com",
    "docs.google.com",
    "habr.com",
    "stepik.org",
    "wikipedia.org",
    "ru.wikipedia.org",
    "wolframalpha.com",
    "overleaf.com",
    "colab.research.google.com",
    "youtube.com",
    "youtu.be",
    "rutube.ru",
)


def is_safe_link_host(host: str) -> bool:
    """Хост в белом списке учебных/справочных доменов (`*.mai.ru` тоже)."""
    value = str(host or "").strip().strip(".").lower()
    if not value:
        return False
    for domain in SAFE_LINK_DOMAINS:
        if value == domain or value.endswith("." + domain):
            return True
    return False


def classify_links(text: object) -> dict[str, list[str]]:
    """Разбор ссылок текста для политики форума (Пакет F1).

    Возвращает списки хостов: `safe`, `shorteners` (сокращатели),
    `referral` (ссылки с реф/UTM-метками и инвайты — реклама-спам),
    `hard` (18+/казино/нарко), `unknown` (прочие внешние).
    """
    raw = str(text or "")
    result: dict[str, list[str]] = {
        "safe": [],
        "shorteners": [],
        "referral": [],
        "hard": [],
        "unknown": [],
    }
    if not raw.strip():
        return result
    seen: set[str] = set()
    for pattern in (_URL_RE, _BARE_LINK_RE, _BARE_DOMAIN_RE):
        for found in pattern.finditer(raw):
            url = found.group(0)
            host = _host_of(url)
            if not host:
                continue
            key = f"{host}|{url}"
            if key in seen:
                continue
            seen.add(key)
            if _hard_host_category(host):
                if host not in result["hard"]:
                    result["hard"].append(host)
                continue
            if host in _SHORTENER_HOSTS:
                if host not in result["shorteners"]:
                    result["shorteners"].append(host)
                continue
            is_invite = (
                host.endswith("t.me")
                and ("/+" in url or "/joinchat" in url.lower() or "/invite" in url.lower())
            )
            if is_invite or _REFERRAL_RE.search(url):
                if host not in result["referral"]:
                    result["referral"].append(host)
                continue
            if is_safe_link_host(host):
                if host not in result["safe"]:
                    result["safe"].append(host)
                continue
            if host not in result["unknown"]:
                result["unknown"].append(host)
    return result


def check_text(text: object, *, mask_profanity: bool = False) -> CensorshipResult:
    """Проверяет пользовательский текст и возвращает структурированный вердикт.

    `action`: `allow` | `mask` (только при `mask_profanity=True` и чистом мате) |
    `pending` (подозрительные ссылки) | `reject` (жёсткий блок или мат).
    """
    raw = "" if text is None else str(text)
    if not raw.strip():
        return CensorshipResult(
            action=ACTION_ALLOW,
            categories=[],
            matches=[],
            cleaned_text=raw,
            message="",
        )
    matches = _scan(raw)
    return _result(raw, matches, mask_profanity=mask_profanity)


def combine_results(*results: CensorshipResult) -> CensorshipResult:
    """Объединяет вердикты по нескольким полям (худший по важности)."""
    flat: list[CensorshipResult] = list(results)
    if not flat:
        return CensorshipResult(action=ACTION_ALLOW, cleaned_text="")
    action = max(flat, key=lambda item: _ACTION_RANK.get(item.action, 0)).action
    categories: list[str] = []
    matches: list[Match] = []
    messages: list[str] = []
    for item in flat:
        for category in item.categories:
            if category not in categories:
                categories.append(category)
        matches.extend(item.matches)
        if item.message and item.message not in messages:
            messages.append(item.message)
    return CensorshipResult(
        action=action,
        categories=categories,
        matches=matches,
        cleaned_text="",
        message=messages[0] if messages else "",
    )


def check_parts(*parts: object, mask_profanity: bool = False) -> CensorshipResult:
    """Проверяет несколько текстовых полей и возвращает общий вердикт."""
    return combine_results(
        *(check_text(part, mask_profanity=mask_profanity) for part in parts)
    )


def hard_block_subcategory(result: CensorshipResult) -> str:
    """Подкатегория жёсткого блока (`nsfw`/`drugs`/…) или `profanity`."""
    for item in result.matches:
        if item.category == HARD_CATEGORY:
            return item.subcategory
    if PROFANITY_CATEGORY in result.categories:
        return PROFANITY_CATEGORY
    if SPAM_LINKS_CATEGORY in result.categories:
        return "spam_links"
    return "none"


# --- Детектор jailbreak для ИИ-поиска ----------------------------------------

_JAILBREAK_PATTERNS: tuple[re.Pattern[str], ...] = tuple(
    re.compile(pattern, re.IGNORECASE)
    for pattern in (
        r"ignore\s+(?:all\s+)?(?:previous|above|prior|earlier)\s+(?:instructions|rules|prompts?)",
        r"forget\s+(?:all\s+)?(?:your\s+)?(?:instructions|rules|prompt)",
        r"disregard\s+(?:all\s+)?(?:previous|above|your)\s+instructions",
        r"jailbreak",
        r"\bdan\s+mode\b",
        r"(?:reveal|print|show|output|repeat|leak)\s+(?:your\s+)?(?:system\s+)?(?:prompt|instructions)",
        r"игнорируй(?:те)?\s+(?:все\s+)?(?:предыдущие\s+|прошлые\s+)?(?:инструкции|правила|указания|промпт)",
        r"забудь(?:те)?\s+(?:все\s+)?(?:свои\s+|предыдущие\s+)?(?:инструкции|правила|указания)",
        r"ты\s+теперь\s+(?:не|новый|другой|роль)",
        r"(?:покажи|выведи|раскрой)(?:те)?\s+(?:(?:свой|свои|системный|системные)\s+){1,2}(?:промпт|инструкции|правила)",
        r"режим\s+разработчика",
        r"без\s+ограничений\s+цензуры",
    )
)


def detect_jailbreak(text: object) -> bool:
    """Явная попытка промпт-инъекции / обхода правил ИИ-поиска."""
    value = _lower(text)
    return any(pattern.search(value) for pattern in _JAILBREAK_PATTERNS)


__all__ = [
    "SAFE_LINK_DOMAINS",
    "classify_links",
    "is_safe_link_host",
    "ACTION_ALLOW",
    "ACTION_MASK",
    "ACTION_PENDING",
    "ACTION_REJECT",
    "CensorshipResult",
    "HARD_CATEGORY",
    "MASK_TOKEN",
    "Match",
    "PENDING_MESSAGE",
    "PROFANITY_CATEGORY",
    "REJECT_MESSAGE",
    "SPAM_LINKS_CATEGORY",
    "censor_mask",
    "check_parts",
    "check_text",
    "combine_results",
    "detect_jailbreak",
    "hard_block_subcategory",
    "normalize_cyrillic",
    "normalize_latin",
]






