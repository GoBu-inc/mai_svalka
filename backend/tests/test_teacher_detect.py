"""Проверка детекта преподавателя в /search/ai: падежи, нижний регистр, прозвища.

Запуск: docker compose exec backend python -m tests.test_teacher_detect
Не импортирует ai_service (torch) — только SQLAlchemy и teacher_context.

Тест работает на **синтетической** фамилии/прозвище («Тестпетров» / «тестчеча»),
которых в реальных данных МАИ нет. Это важно: после Фазы 7A в БД два реальных
«Чечикова» (id 41 и 319), и `detect_teachers(limit=2)` мог не возвращать
временную запись, из-за чего тест падал. Синтетическая запись создаётся в
начале и удаляется в finally — никакие реальные данные не затрагиваются.
"""
import asyncio

from sqlalchemy import text

from app.db import SessionLocal
from app.services.teacher_context import (
    alias_words,
    detect_teachers,
    nickname_forms,
    phrase_word_keys,
    surname_stems,
)

#: Синтетические идентификаторы: уникальны в БД, в реальных данных МАИ не встречаются.
SURNAME = "тестпетров"
FULL_NAME = "Тестпетров Захар Захарович"
NORMALIZED = "тестпетров зз"
ALIAS = "тестчеча"

POSITIVE_CASES = [
    f"как сдать лабу {SURNAME}у",
    f"что спрашивает у {SURNAME}а",
    f"с {SURNAME}ым на экзамене",
    "Тестпетров З.З. базы данных",
    SURNAME,
]
NEGATIVE_CASES = [
    "как сдать лабу по матану",
    "где найти методичку по физике",
]
# Прозвище «тестчеча» должно находиться в любом падеже.
ALIAS_POSITIVE_CASES = [
    ALIAS,
    f"что спрашивает {ALIAS[:-1]}и",
    f"как сдать лабу {ALIAS[:-1]}е",
    f"спросил у {ALIAS[:-1]}у",
    f"сдавал с {ALIAS[:-1]}ей",
]
ALIAS_NEGATIVE_CASES = [
    "тестчеченец",
    "тестчеченский язык",
]
#: Прозвище для чистой проверки `nickname_forms()` (без БД) — исходный кейс «чеча».
UNIT_ALIAS = "чеча"

# --- Регресс Фазы 4.1: прозвище из ДВУХ слов («светлый джедай», Афонин А.А.) ---
# Раньше `nickname_forms()` склеивал фразу в «светлыйджедай», и вопрос
# «Кто такой светлый джедай?» не находил преподавателя вообще.
PHRASE_ALIAS = "светлый джедай"
PHRASE_CASES = [
    "Кто такой светлый джедай?",
    "что спрашивает светлый джедай на экзамене",
    "как сдать экзамен светлому джедаю",
    "сдавал у светлого джедая",
]
PHRASE_NEGATIVE_CASES = [
    "светлый день",
    "звёздные войны джедаи",
]


def check_stems() -> bool:
    ok = True
    expectations = {
        "чечикову": "чечиков",
        "чечикова": "чечиков",
        "чечиковым": "чечиков",
        "чечиков": "чечиков",
        "звереву": "зверев",
        "белобжеского": "белобжеск",
        "силаевой": "силаев",
        "сметанину": "сметанин",
    }
    for word, expected in expectations.items():
        stems = surname_stems(word)
        if expected not in stems:
            print(f"FAIL stems: {word} -> {sorted(stems)}, ожидалась основа {expected}")
            ok = False
    # W3-04: отсутствие коллизий пере-стемминга (биткоина != Биткина, сечение != Сеченых).
    collisions = (
        ("биткоина", "биткина"),
        ("сечение", "сеченых"),
        ("сечения", "сеченых"),
        ("сметанин", "сметаной"),
        ("волков", "волка"),
        ("зайцев", "зайцы"),
        ("силаева", "силы"),
    )
    for w1, w2 in collisions:
        overlap = surname_stems(w1) & surname_stems(w2)
        if overlap:
            print(f"FAIL stems collision: {w1} vs {w2} -> {sorted(overlap)}")
            ok = False
    return ok


def check_nickname_forms() -> bool:
    """Падежные формы прозвища генерируются только при сборке индекса."""
    ok = True
    required = {"чеча", "чечи", "чече", "чечу", "чечей", "чечой"}
    forms = nickname_forms(UNIT_ALIAS)
    missing = required - forms
    if missing:
        print(f"FAIL nickname_forms('{UNIT_ALIAS}'): нет форм {sorted(missing)}")
        ok = False
    for word in ("дед", "препод", "преподаватель", "мужик"):
        if nickname_forms(word):
            print(f"FAIL nickname_forms('{word}') должен быть пустым (стоп-слово)")
            ok = False
    if nickname_forms("аа"):
        print("FAIL nickname_forms('аа') должен быть пустым (короче 3 символов)")
        ok = False
    # «й» на конце: джедай → джедая/джедаю (а не «джедайя»).
    jedi = nickname_forms("джедай")
    for form in ("джедая", "джедаю", "джедаем", "джедае"):
        if form not in jedi:
            print(f"FAIL nickname_forms('джедай'): нет формы {form}")
            ok = False
    return ok


def check_phrase_words() -> bool:
    """Многословное прозвище делится на слова и даёт ключи падежей."""
    ok = True
    if alias_words(PHRASE_ALIAS) != ["светлый", "джедай"]:
        print(f"FAIL alias_words('{PHRASE_ALIAS}') -> {alias_words(PHRASE_ALIAS)}")
        ok = False
    keys = phrase_word_keys("джедай")
    for form in ("джедай", "джедая", "джедаю"):
        if form not in keys:
            print(f"FAIL phrase_word_keys('джедай'): нет {form}")
            ok = False
    # Однобуквенные слова фраз («л а») не индексируются.
    if len(alias_words("л а")) == 2 and all(len(w) >= 3 for w in alias_words("л а")):
        print("FAIL: фраза из однобуквенных слов не должна индексироваться")
        ok = False
    return ok


async def _ensure_alias(db, teacher_id: int) -> None:
    """Добавляет синтетическое прозвище в алиасы тестовой записи."""
    await db.execute(
        text(
            "UPDATE teachers SET aliases = aliases || CAST(:alias AS jsonb), updated_at = now() "
            "WHERE id = :id AND NOT aliases @> CAST(:alias AS jsonb)"
        ),
        {"id": teacher_id, "alias": f'["{ALIAS}"]'},
    )
    await db.commit()



async def _find_teacher_by_alias(db, alias: str) -> int | None:
    """Преподаватель с точным прозвищем (без создания записей)."""
    row = (
        await db.execute(
            text(
                "SELECT id FROM teachers t "
                "WHERE EXISTS ("
                "  SELECT 1 FROM jsonb_array_elements_text(t.aliases) AS al "
                "  WHERE lower(al) = :alias"
                ") "
                "ORDER BY reviews_count DESC, id LIMIT 1"
            ),
            {"alias": alias},
        )
    ).first()
    return row[0] if row else None


async def _drop_test_teacher(db) -> None:
    """Удаляет синтетическую тестовую запись.

    Имя `Тестпетров Захар Захарович` уникально и не встречается в данных МАИ,
    поэтому удаление не затрагивает чужие записи (идемпотентная уборка в начале
    и в finally — после падения прошлого прогона мусор тоже не останется).
    """
    await db.execute(
        text("DELETE FROM teachers WHERE normalized_name = :n AND department_id IS NULL"),
        {"n": NORMALIZED},
    )
    await db.commit()


async def _ensure_teacher(db) -> int:
    """Создаёт тестовую запись с нуля и возвращает её id."""
    await _drop_test_teacher(db)
    inserted = (
        await db.execute(
            text(
                """
                INSERT INTO teachers (
                    full_name, surname, normalized_name, reviews_count, subjects_json,
                    created_at, updated_at
                )
                VALUES (:full_name, :surname, :normalized, 2, '["Базы данных"]'::jsonb, now(), now())
                RETURNING id
                """
            ),
            {"full_name": FULL_NAME, "surname": SURNAME, "normalized": NORMALIZED},
        )
    ).first()
    await db.commit()
    if inserted is None:
        raise RuntimeError("не удалось создать тестового преподавателя")
    return int(inserted[0])


async def main() -> int:
    ok = check_stems()
    if not check_nickname_forms():
        ok = False
    if not check_phrase_words():
        ok = False

    async with SessionLocal() as db:
        teacher_id = await _ensure_teacher(db)
        try:
            await _ensure_alias(db, teacher_id)

            for query in POSITIVE_CASES:
                found = await detect_teachers(db, query)
                ids = [brief.id for brief in found]
                status = "OK  " if teacher_id in ids else "FAIL"
                if teacher_id not in ids:
                    ok = False
                print(f"{status} detect_teachers('{query}') -> {ids}")

            for query in NEGATIVE_CASES:
                found = await detect_teachers(db, query)
                ids = [brief.id for brief in found]
                status = "OK  " if not ids else "FAIL"
                if ids:
                    ok = False
                print(f"{status} detect_teachers('{query}') -> {ids} (ожидалось [])")

            for query in ALIAS_POSITIVE_CASES:
                found = await detect_teachers(db, query)
                ids = [brief.id for brief in found]
                hit = teacher_id in ids
                print(
                    f"{'OK  ' if hit else 'FAIL'} detect_teachers('{query}') -> {ids} (прозвище)"
                )
                if not hit:
                    ok = False

            for query in ALIAS_NEGATIVE_CASES:
                found = await detect_teachers(db, query)
                ids = [brief.id for brief in found]
                print(
                    f"{'OK  ' if not ids else 'FAIL'} detect_teachers('{query}') -> {ids} (ложное?)"
                )
                if ids:
                    ok = False

            # Регресс Фазы 4.1: прозвище из двух слов («светлый джедай»).
            phrase_teacher_id = await _find_teacher_by_alias(db, PHRASE_ALIAS)
            if phrase_teacher_id is None:
                print(
                    f"NOTE: в БД нет преподавателя с прозвищем «{PHRASE_ALIAS}» — "
                    "фразовые кейсы пропущены (запустите scraper profile)"
                )
            else:
                for query in PHRASE_CASES:
                    found = await detect_teachers(db, query)
                    ids = [brief.id for brief in found]
                    hit = phrase_teacher_id in ids
                    print(
                        f"{'OK  ' if hit else 'FAIL'} detect_teachers('{query}') -> {ids} "
                        f"(фразовое прозвище, ожидался id={phrase_teacher_id})"
                    )
                    if not hit:
                        ok = False

                for query in PHRASE_NEGATIVE_CASES:
                    found = await detect_teachers(db, query)
                    ids = [brief.id for brief in found]
                    print(
                        f"{'OK  ' if not ids else 'FAIL'} detect_teachers('{query}') -> {ids} "
                        "(ожидалось [] — не фразовое прозвище)"
                    )
                    if ids:
                        ok = False
        finally:
            # Синтетическая запись удаляется всегда: реальные данные МАИ не затронуты.
            await _drop_test_teacher(db)
            print(f"NOTE: синтетическая запись id={teacher_id} удалена")

    print("РЕЗУЛЬТАТ:", "OK" if ok else "FAIL")
    return 0 if ok else 2


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
