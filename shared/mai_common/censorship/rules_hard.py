"""Правила жёсткого блока (NSFW, наркотики, экстремизм, угрозы, спам) и контекстные фильтры."""
from __future__ import annotations

import re

from . import HARD_CATEGORY, PROFANITY_CATEGORY
from .rules_profanity import _PROF_EN_PATTERNS, _PROF_RU_PATTERNS, _SEP, _spaced_profanity_span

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
    # W0-02a (P1-21): «Анал. геометрия», «анал. химия» — учебные сокращения.
    (
        "nsfw",
        "ru_anal",
        r"(?<![а-яa-z])а+н+а+л+(?:ь+н+[а-я]*(?![а-я])|(?![а-я]|\.|\s*(?:геом|хим|мех|функц"
        r"|метод|сигн|продолж|реш|выраж|вид|данн|систем)))",
    ),
    # W0-02a (P1-21): голая «вебкамера»/«webcam» — лабы по OpenCV, не NSFW.
    (
        "nsfw",
        "ru_webcam",
        r"(?<![а-яa-z])в+е+б+[\s-]?к+а+м+[а-я]*[\s-]*(?:модел[а-я]*|студи[а-я]*|шоу|порно"
        r"|эрот[а-я]*|секс[а-я]*|интим[а-я]*|18\+|работ[а-я]*\s+для\s+девушек)",
    ),
    (
        "nsfw",
        "en_webcam",
        r"(?<![a-z])web[\s-]?cams?[\s-]*(?:girl[a-z]*|model[a-z]*|sex|porn|xxx|adult|show)",
    ),
    (
        "nsfw",
        "ru_18plus_context",
        r"(?<!\d)18\+[\s\S]{0,40}(?:контент|видео|сайт|канал|фото|порно|секс|ссылка|перейти|взросл)",
    ),
    (
        "nsfw",
        "ru_18plus_context_before",
        r"(?:порно|секс|эрот[а-я]*|интим[а-я]*|взросл[а-я]*|нюдс[а-я]*|знакомств[а-я]*"
        r"|обнаж[а-я]*)[\s\S]{0,40}(?<!\d)18\+",
    ),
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
    # Контекст «симулятор спайс»/LTspice исключается в `_CONTEXT_BEFORE_EXCLUDE`.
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
    ("extremism", "ru_terror", r"(?<![а-яa-z])т+е+р+р+о+р+(?:и+з+м|и+с+т)[а-я]*"),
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
    ("threats_doxxing", "ru_pokonchi", r"(?<![а-яa-z])п+о+к+о+н+ч+[а-я]*\s+с+\s+с+о+б+о+й"),
    ("threats_doxxing", "ru_povesitsya", r"(?<![а-яa-z])п+о+в+е+с+ь+с+я+"),
    ("threats_doxxing", "ru_udavis", r"(?<![а-яa-z])у+д+а+в+и+с+ь+"),
    ("threats_doxxing", "ru_sprygni", r"(?<![а-яa-z])с+п+р+ы+г+н+и+"),
    ("threats_doxxing", "ru_rezh_veny", r"(?<![а-яa-z])р+е+ж+ь+\s+в+е+н+ы+"),
    ("threats_doxxing", "ru_vskroy_veny", r"(?<![а-яa-z])в+с+к+р+о+й+\s+в+е+н+ы+"),
    ("threats_doxxing", "ru_sdohni", r"(?<![а-яa-z])с+д+о+х+н+и+(?![а-я])"),
    # W0-02a (P1-21): «пришли докс»/«гугл докс» — документы, не доксинг.
    ("threats_doxxing", "ru_doxing", r"(?<![а-яa-z])(?:д+о+к+с+и+н+г+[а-я]*|з+а+д+о+к+с+и+[а-я]*)"),
    (
        "threats_doxxing",
        "ru_dox_threat",
        r"(?<![а-яa-z])(?:сделать|сделаю|заказать|закажу|солью|сольем|угроз[а-я]*|слив[а-я]*)"
        r"\s+докс(?![а-яa-z])|(?<![а-яa-z])докс\s+на\s+",
    ),
    # W0-02a (P1-21): «деанонимизация трафика Tor» — учебный термин ИБ.
    (
        "threats_doxxing",
        "ru_deanon",
        r"(?<![а-яa-z])(?:з+а+д+е+а+н+о+н+[а-я]*|д+е+а+н+о+н+(?:и+т+[а-я]*|ю+|и+м+|я+т+"
        r"|и+л+[а-я]*|е+н+[а-я]*|а+|у+|о+м+)?(?![а-я]))",
    ),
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
    ("gambling_spam", "ru_stavki_sport", r"(?<![а-яa-z])с+т+а+в+к+и+\s+н+а+\s+с+п+о+р+т+"),
    ("gambling_spam", "ru_frispin", r"(?<![а-яa-z])ф+р+и+с+п+и+н+[а-я]*"),
    # Контекст обязателен (`_CONTEXT_REQUIRE`): «Есть промокод на Stepik?» — норма.
    ("gambling_spam", "ru_promokod", r"(?<![а-яa-z])п+р+о+м+о+к+о+д+[а-я]*"),
    ("gambling_spam", "ru_igrovye_avtomaty", r"(?<![а-яa-z])и+г+р+о+в+ы+е?\s+а+в+т+о+м+а+т+[а-я]*"),
    (
        "gambling_spam",
        "crypto_scam",
        r"(?:крипт[а-я]*|биткоин[а-я]*|btc|usdt)[^.!?]{0,30}(?:(?<![а-яёa-z0-9])памп(?:а|у|ом|е|ы|ов|ам|ами|ах|инг[а-яё]*)?(?![а-яёa-z0-9])|удво|x100|x50|сигнал[а-я]*\s+для|"
        r"быстр[а-я]*\s+заработ|без\s+вложений|гарантированн)"
        r"|(?:(?<![а-яёa-z0-9])памп(?:а|у|ом|е|ы|ов|ам|ами|ах|инг[а-яё]*)?(?![а-яёa-z0-9])|удвоение\s+депозита|быстрый\s+заработ[а-я]*|заработок\s+от\s+\d+|без\s+вложений"
        r"|гарантированн[а-я]*\s+(?:доход|прибыл|заработ)|сигналы\s+для\s+трейдеров)",
    ),
    ("gambling_spam", "ru_rozygrysh", r"(?<![а-яa-z])р+о+з+ы+г+р+ы+ш+[а-я]*\s+п+р+и+з+[а-я]*"),
    (
        "gambling_spam",
        "ru_nakrutka",
        r"(?<![а-яa-z])н+а+к+р+у+т+к+[а-я]*\s+(?:п+о+д+п+и+с+ч+и+к|л+а+й+к|п+р+о+с+м+о+т+р|г+о+л+о+с)",
    ),
    # Контекст обязателен: «Отдам конспекты по матану, пишите в лс» — норма.
    ("gambling_spam", "ru_pishi_v_ls", r"(?<![а-яa-z])п+и+ш+и+(?:те)?\s+в\s+л+с"),
    ("gambling_spam", "ru_podpishis", r"(?<![а-яa-z])п+о+д+п+и+ш+и+(?:те)?сь\s+н+а\s+к+а+н+а+л"),
    ("gambling_spam", "ru_podpiska_kanal", r"(?<![а-яa-z])п+о+д+п+и+с+к+а+\s+н+а\s+к+а+н+а+л"),
    # Контекст обязателен: «переходите по ссылке https://mai.ru/met» — норма.
    ("gambling_spam", "ru_perehodi_ssylka", r"(?<![а-яa-z])п+е+р+е+х+о+д+и+(?:те)?\s+п+о\s+с+с+ы+л+к+е"),
    ("gambling_spam", "ru_nashi_menedzhery", r"(?<![а-яa-z])н+а+ш+и\s+м+е+н+е+д+ж+е+р+ы"),
    ("gambling_spam", "ru_shema_zarabotka", r"(?<![а-яa-z])с+х+е+м+а+\s+з+а+р+а+б+о+т+к+а+"),
    ("gambling_spam", "ru_erid", r"(?<![а-яa-z])е+р+и+д+(?![а-яa-z])"),
)

# --- Контекстные фильтры правил (P1-21) ---------------------------------------

_COMMERCE_CONTEXT = (
    r"(?<![а-яa-z])(?:на\s+заказ|заказ[а-я]*|недорог[а-я]*|дешев[а-я]*|цен[аыуе](?![а-я])|прайс[а-я]*"
    r"|руб(?:л[а-я]*)?(?![а-я])|оплат[а-я]*|предоплат[а-я]*|заработ(?:ок|ка|ай|ать|айте)"
    r"|подработ[а-я]*|доход[а-я]*|скидк[а-я]*|акци[яи](?![а-я])|продам|продаю|продаж[а-я]*"
    r"|куплю|купить|решу|решаю|сделаю|выполн(?:ю|яю|яем|им)(?![а-я])|казино|ставк[а-я]*"
    r"|бонус[а-я]*|интим[а-я]*|услуг[а-я]*|вакансия|работа\s+на\s+дому)|₽|18\+"
)
_SPAM_CONTEXT = (
    r"(?<![а-яa-z])(?:казино|ставк[а-я]*|бонус[а-я]*|подпис(?:ывайся|ывайтесь|ись|итесь)|канал[а-я]*"
    r"|заработ(?:ок|ка|ай|ать|айте)|розыгрыш[а-я]*|приз[а-я]*|порно|интим[а-я]*|знакомств[а-я]*"
    r"|крипт[а-я]*|выигр[а-я]*|промокод[а-я]*|деньг[а-я]*|доход[а-я]*|скидк[а-я]*)|18\+"
)
_GAMBLING_CONTEXT = (
    r"(?<![а-яa-z])(?:казино|ставк[а-я]*|бонус[а-я]*|фриспин[а-я]*|депозит[а-я]*|букмекер[а-я]*"
    r"|слот[а-я]*|выигр[а-я]*|вулкан[а-я]*|заработ[а-я]*|крипт[а-я]*|рулетк[а-я]*|покер[а-я]*"
    r"|бесплатн[а-я]*\s+(?:деньг|спин))|1xbet|1win"
)
_SLOT_CONTEXT = (
    r"на\s+деньги|онлайн|казино|вулкан[а-я]*|слот[а-я]*|бонус[а-я]*|фриспин[а-я]*|депозит[а-я]*"
    r"|выигр[а-я]*|играть\s+бесплатно"
)

#: Правило срабатывает только при наличии контекста в окне ±150 символов.
_CONTEXT_REQUIRE: dict[str, re.Pattern[str]] = {
    "ru_pishi_v_ls": re.compile(_COMMERCE_CONTEXT),
    "ru_perehodi_ssylka": re.compile(_SPAM_CONTEXT),
    "ru_promokod": re.compile(_GAMBLING_CONTEXT),
    "ru_igrovye_avtomaty": re.compile(_SLOT_CONTEXT),
}
_CONTEXT_WINDOW = 150
#: Учебный контекст перед совпадением (конец окна) отменяет срабатывание.
_CONTEXT_BEFORE_EXCLUDE: dict[str, re.Pattern[str]] = {
    "ru_spays": re.compile(
        r"(?:(?<![а-яa-z])(?:симулятор[а-я]*|модел[а-я]*|схем[а-я]*|программ[а-я]*)[\s:«\"'-]*"
        r"|(?:lt|p|ng|h|лт|нг)[\s-]?)$"
    ),
}
#: Учебный контекст сразу после совпадения отменяет срабатывание.
_CONTEXT_AFTER_EXCLUDE: dict[str, re.Pattern[str]] = {
    "ru_spays": re.compile(r"[\s-]*(?:симулятор|модел|схем|spice)"),
}

#: Общие юридические термины, допустимые в учебно-правовой рамке.
_LEGAL_GENERIC_RULES = frozenset({"ru_narkotiki", "ru_terror", "ru_ekstremizm"})
_LEGAL_GENERIC_RE = re.compile(r"н+а+р+к+о+(?:т+и+к|м+а+н)|т+е+р+р+о+р+и+з+м|э+к+с+т+р+е+м+и+з+м")
_LEGAL_FRAME_RE = re.compile(
    r"ответственност[а-я]*\s+за|противодейств[а-я]+|профилактик[а-я]+|борьб[а-я]+\s+с"
    r"|уголовн[а-я]+\s+(?:кодекс|ответственност|прав)|(?<![а-яa-z])(?:ук|коап)\s+рф"
    r"|правоведен[а-я]+|безопасност[а-я]+\s+жизнедеятельност"
)
#: Продажа/призыв/рецепт рядом с термином — рамка не спасает.
_LEGAL_DENY_RE = re.compile(
    r"(?<![а-яa-z])(?:куп(?:и|ить|лю|ит|ят)[а-я]*|прода(?:м|ю|ж|ет|ют)[а-я]*|достав(?:к|л)[а-я]*"
    r"|закладк[а-я]*|клад(?![а-я])|заказ(?:ать|ывай)[а-я]*|рецепт[а-я]*|приготов[а-я]*"
    r"|синтез[а-я]*|сварить|присоединя[а-я]*|вступа(?:й|йте)(?![а-я])|поддержи(?:те)?(?![а-я])"
    r"|взрыва[а-я]*|убива[а-я]*|тг(?![а-я])|телеграм[а-я]*)"
)

_RULES: list[tuple[str, str, str, re.Pattern[str]]] = []


def _compile_rules() -> None:
    if _RULES:
        return
    for name, pattern in _PROF_RU_PATTERNS + _PROF_EN_PATTERNS:
        _RULES.append((PROFANITY_CATEGORY, "profanity", name, re.compile(pattern)))
    for subcategory, name, pattern in _HARD_PATTERNS_A + _HARD_PATTERNS_B:
        _RULES.append((HARD_CATEGORY, subcategory, name, re.compile(pattern)))


def _accept(
    category: str, name: str, pattern: re.Pattern[str], view: str, start: int, end: int
) -> tuple[int, int] | None:
    """Контекстные фильтры правила; `None` — совпадение отброшено."""
    if category == PROFANITY_CATEGORY:
        fixed = _spaced_profanity_span(pattern, view, start, end)
        if fixed is None:
            return None
        start, end = fixed
    required = _CONTEXT_REQUIRE.get(name)
    if required is not None:
        window = view[max(0, start - _CONTEXT_WINDOW) : end + _CONTEXT_WINDOW]
        if not required.search(window):
            return None
    before = _CONTEXT_BEFORE_EXCLUDE.get(name)
    if before is not None and before.search(view[max(0, start - 48) : start]):
        return None
    after = _CONTEXT_AFTER_EXCLUDE.get(name)
    if after is not None and after.match(view, end):
        return None
    if (
        name in _LEGAL_GENERIC_RULES
        and _LEGAL_GENERIC_RE.match(view, start)
        and _LEGAL_FRAME_RE.search(view)
        and not _LEGAL_DENY_RE.search(view)
    ):
        return None
    return start, end


def _collapse_repeats(view: str) -> tuple[str, list[int]]:
    """Схлопывает подряд идущие одинаковые буквы с картой индексов в `view`."""
    out: list[str] = []
    pos_map: list[int] = []
    for pos, ch in enumerate(view):
        if out and ch == out[-1] and ch.isalpha():
            continue
        out.append(ch)
        pos_map.append(pos)
    return "".join(out), pos_map
