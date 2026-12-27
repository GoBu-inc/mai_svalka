"""Автономные тесты пакета W1-01b: удаление GigaChat, P2-15 и ремонт заголовков P1-24.

Запуск: `docker compose exec -T backend python -m tests.test_w1_01b_cleanup_and_privacy`
Совместим с лёгким CI без `torch` и без обязательной живой БД.
"""
from __future__ import annotations

import ast
import os
from pathlib import Path

from app import llm_client
from app.config import Settings
from app.seeds import repair_w1_01b_scientist_titles as repair
from app.services import extractors, privacy, public_sanitize

APP_DIR = Path(__file__).resolve().parents[1] / "app"

REMOVED_GIGACHAT_FIELDS = (
    "gigachat_credentials",
    "gigachat_scope",
    "gigachat_model",
    "gigachat_base_url",
    "gigachat_fallback_base_url",
    "gigachat_timeout",
    "gigachat_verify_ssl",
)


def test_p3_01_no_gigachat_in_backend() -> None:
    for field in REMOVED_GIGACHAT_FIELDS:
        assert field not in Settings.model_fields, f"поле {field} осталось в Settings"

    # Settings не должен падать при наличии legacy GIGACHAT_CREDENTIALS в env.
    prev = os.environ.get("GIGACHAT_CREDENTIALS")
    os.environ["GIGACHAT_CREDENTIALS"] = "legacy-dummy-value"
    try:
        loaded = Settings(
            database_url="postgresql+asyncpg://u:p@localhost:5432/db",
            redis_url="redis://localhost:6379/0",
            minio_endpoint="localhost:9000",
            minio_access_key="ak",
            minio_secret_key="sk",
            llm_provider="gigachat",
        )
        assert not hasattr(loaded, "gigachat_credentials")
    finally:
        if prev is None:
            os.environ.pop("GIGACHAT_CREDENTIALS", None)
        else:
            os.environ["GIGACHAT_CREDENTIALS"] = prev

    # В llm_client не должно быть мёртвых _giga_* и заглушек gigachat_chat*.
    giga_attrs = [name for name in dir(llm_client) if "giga" in name.lower()]
    assert not giga_attrs, f"остались GigaChat-атрибуты в llm_client: {giga_attrs}"

    # Безопасная нормализация legacy значения LLM_PROVIDER=gigachat → deepseek.
    orig_settings = llm_client.settings
    try:
        llm_client.settings = loaded
        assert llm_client.provider() == "deepseek"
        assert llm_client.fallback_provider() is None
        assert llm_client.provider_chain() == ["deepseek"]
    finally:
        llm_client.settings = orig_settings

    # Проверяем переименование ask_gigachat → ask_llm через AST (без импорта torch).
    ai_source = (APP_DIR / "ai_service.py").read_text(encoding="utf-8")
    tree = ast.parse(ai_source)
    func_names = {
        node.name
        for node in ast.walk(tree)
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
    }
    assert "ask_llm" in func_names, "в ai_service.py нет ask_llm"
    assert "ask_gigachat" not in func_names, "в ai_service.py осталась ask_gigachat"

    ai_search_pkg_src = "\n".join(
        p.read_text(encoding="utf-8")
        for p in sorted((APP_DIR / "services" / "ai_search").glob("*.py"))
    )
    search_source = (
        (APP_DIR / "routers" / "search.py").read_text(encoding="utf-8")
        + "\n"
        + ai_search_pkg_src
    )
    assert "ask_llm" in search_source and "ask_gigachat" not in search_source


def test_p2_15_teacher_and_review_sanitization() -> None:
    assert public_sanitize.sanitize_teacher_text(None) is None
    assert public_sanitize.sanitize_teacher_text("") == ""

    bio = (
        "Профессор Иванов И.И., автор пособия «Теорема Гаусса». "
        "Официальная почта кафедры: kaf806@mai.ru. "
        "Личные контакты: student@gmail.com, +7 999 123-45-67, https://t.me/leak_user, "
        "https://vk.com/id12345, https://github.com/student/repo, хуй."
    )
    clean_bio = public_sanitize.sanitize_teacher_text(bio) or ""
    assert "Иванов И.И." in clean_bio
    assert "Теорема Гаусса" in clean_bio
    assert "kaf806@mai.ru" in clean_bio
    assert "student@gmail.com" not in clean_bio
    assert "999 123-45-67" not in clean_bio
    assert "t.me/leak_user" not in clean_bio
    assert "vk.com/id12345" not in clean_bio
    assert "github.com/student" not in clean_bio
    assert "хуй" not in clean_bio and "[***]" in clean_bio

    cleaned_list = public_sanitize.sanitize_teacher_list(
        [
            "",
            "   ",
            "Физика",
            "Физика",
            "хуй",
            "купить мефедрон",
            "student@gmail.com",
            "Термех +7 999 111-22-33",
        ]
    )
    assert cleaned_list == ["Физика", "Термех [скрыто]"], cleaned_list

    # official_url: легитимные ссылки mai.ru сохраняются 1:1, личные/соцсети/userinfo блокируются.
    mai_url = "https://mai.ru/education/studies/schedule/ppc.php?guid=966bef6f-1d99-11e0-9baf-1c6f65450efa"
    inst_url = "https://institutes.mai.ru/engineering/902_book/"
    assert public_sanitize.sanitize_official_url(mai_url) == mai_url
    assert public_sanitize.sanitize_official_url(inst_url) == inst_url
    assert public_sanitize.sanitize_official_url("https://t.me/teacher") is None
    assert public_sanitize.sanitize_official_url("https://vk.com/id1") is None
    assert public_sanitize.sanitize_official_url("mailto:kaf@mai.ru") is None
    assert public_sanitize.sanitize_official_url("https://user:pass@mai.ru/") is None
    assert public_sanitize.sanitize_official_url("https://example.com/?q=хуй") is None

    # Отзывы: сохраняем ФИО преподавателя и учёных, маскируем паспорта/студбилеты/группы/мат.
    review_raw = (
        "Преподаватель Петров А.В. отлично объясняет теорему Гаусса и закон Ома. "
        "Мой паспорт серия 45 10 № 654321 и ещё 4510 123456, студбилет 123456, "
        "я из М8О-307Б-23 и 1МО-105Б, хуй, звоните +7 999 888-77-66."
    )
    clean_review = public_sanitize.sanitize_review_text(review_raw)
    assert "Петров А.В." in clean_review
    assert "Гаусса" in clean_review and "Ома" in clean_review
    assert "654321" not in clean_review and "123456" not in clean_review
    assert "М8О-307Б-23" not in clean_review and "1МО-105Б" not in clean_review
    assert "999 888-77-66" not in clean_review
    assert "хуй" not in clean_review and "[***]" in clean_review

    assert public_sanitize.sanitize_review_source_url("bot:review") == "bot:review"
    assert (
        public_sanitize.sanitize_review_source_url("https://mai-sten.online/teachers/123")
        == "https://mai-sten.online/teachers/123"
    )
    assert public_sanitize.sanitize_review_source_url("https://t.me/spam_channel") == ""
    assert public_sanitize.sanitize_review_source_url("https://vk.com/spam") == ""


def test_p2_15_og_and_error_message() -> None:
    og_cleaned = public_sanitize.sanitize_og_text(
        "Тест хуй <b>x</b> kaf806@mai.ru М8О-307Б-23 4510 123456 [Vision: Секретный текст]"
    )
    assert "хуй" not in og_cleaned and "[***]" in og_cleaned
    assert "kaf806@mai.ru" not in og_cleaned
    assert "М8О-307Б-23" not in og_cleaned
    assert "4510 123456" not in og_cleaned
    assert "Vision" not in og_cleaned and "Секретный текст" not in og_cleaned
    assert public_sanitize.sanitize_og_text("RuntimeError: boom /app/app/worker.py") == ""

    safe = public_sanitize.SAFE_PROCESSING_ERROR_MESSAGE
    for raw_err, st in (
        ("RuntimeError: boom", "failed"),
        ("S3Error: S3 operation failed; code: NoSuchKey", "failed"),
        ("enqueue_failed: redis connection refused", "failed"),
        ("Traceback (most recent call last):\n  File '/app/app/worker.py'", "ready"),
        ("SELECT * FROM materials WHERE id = 1", "ready"),
        ("произвольный сбой", "failed"),
    ):
        assert public_sanitize.sanitize_public_error_message(raw_err, status=st) == safe, raw_err

    # Штатные русские пометки сохраняются (и очищаются от ПДн/групп/мата).
    for note in (
        extractors.DOC_UNSUPPORTED_NOTE,
        extractors.OCR_EMPTY_NOTE,
        extractors.OCR_LIMIT_NOTE.format(pages=5),
        extractors.NO_TEXT_NOTE,
    ):
        out = public_sanitize.sanitize_public_error_message(note, status="ready")
        assert out == note, (note, out)

    vision_note = "[Vision: Конспект группы М30-111Б, студент Иванов И.И., хуй]"
    cleaned_note = public_sanitize.sanitize_public_error_message(vision_note, status="ready") or ""
    assert cleaned_note.startswith("[Vision:")
    assert "М30-111Б" not in cleaned_note
    assert "Иванов И.И." not in cleaned_note
    assert "хуй" not in cleaned_note and "[***]" in cleaned_note


def test_p1_24_title_repair_logic() -> None:
    cases = [
        (
            {
                "title": "Конспект по электромагнитной индукции: опыты , закон Фарадея и расчёт ЭДС",
                "error_message": "[Vision: Конспект по электромагнитной индукции: опыты Фарадея, закон Фарадея и расчёт ЭДС]",
            },
            "опыты Фарадея, закон Фарадея",
        ),
        (
            {
                "title": "Конспект по электростатике: теорема , поле плоскости, сферы и шара",
                "error_message": "[Vision: Конспект по электростатике: теорема Гаусса, поле плоскости, сферы и шара]",
            },
            "теорема Гаусса",
        ),
        (
            {
                "title": "Конспект по теории графов: планарность, формула , теорема , алгоритм укладки",
                "error_message": "[Vision: Конспект по теории графов: планарность, формула Эйлера, теорема Понтрягина–Куратовского, алгоритм укладки]",
            },
            "Понтрягина–Куратовского",
        ),
        (
            {
                "title": "Конспект по математическому анализу: знакочередующиеся ряды, признаки , Лейбница",
                "error_message": "[Vision: Конспект по математическому анализу: знакочередующиеся ряды, признаки Дирихле, Лейбница и Абеля]",
            },
            "признаки Дирихле, Лейбница и Абеля",
        ),
        (
            {
                "title": "Вопросы к зачету по дисциплине « », 1 семестр (МАИ, группа 24.00.00)",
                "error_message": "[Vision: Вопросы к зачету по дисциплине «История России», 1 семестр (МАИ, группа 24.00.00)]",
            },
            "«История России»",
        ),
        (
            {
                "title": "Домашнее задание на доске: просмотр фильмов « » и « »",
                "error_message": "[Vision: Домашнее задание на доске: просмотр фильмов « » и « »]",
            },
            "Домашнее задание на доске: просмотр фильмов",
        ),
        (
            {
                "title": "Конспект: гипотеза , законы Больцмана и смещения",
                "description": "гипотеза и формула Планка, закон Стефана — Больцмана, законы смещения Вина",
            },
            "гипотеза Планка",
        ),
        (
            {
                "title": "Конспект: матрица , положительная определённость и критерий",
                "description": "определение матрицы Грама, критерий Сильвестра",
            },
            "матрица Грама",
        ),
        (
            {
                "title": "Конспект лекции «Понятие алгоритма»: свойства, исполнитель, примеры (игра , алгоритм )",
                "error_message": "[Vision: Конспект лекции «Понятие алгоритма»: свойства, исполнитель, примеры (игра Баше, алгоритм Евклида)]",
            },
            "игра Баше, алгоритм Евклида",
        ),
        (
            {
                "title": "Конспект: возведение комплексных чисел в степень (формула )",
                "description": "Примеры возведения в степень, затем применение формулы Муавра с cos и sin.",
            },
            "формула Муавра",
        ),
        (
            {
                "title": "Конспект по интерференции света: условия когерентности и метод",
                "description": "Разобран метод интерференции Юнга с геометрическим выводом разности хода.",
            },
            "метод Юнга",
        ),
        (
            {
                "title": "Определение тригонометрического ряда и ряда",
                "content_text": ("а " * 1300) + "Если ряд Фурье функции сходится к ней.",
            },
            "ряда Фурье",
        ),
        (
            {
                "title": "1 и 3 по начертательной геометрии: пирамида и пересечение конуса с плоскостью",
                "error_message": "[Vision: Эпюры 1 и 3 по начертательной геометрии: пирамида и пересечение конуса с плоскостью]",
            },
            "Эпюры 1 и 3",
        ),
    ]
    for kwargs, expected in cases:
        repaired, _method = repair.repair_title(**kwargs)
        assert expected in repaired, f"{kwargs['title']!r} -> {repaired!r}, ожидалось {expected!r}"
        assert not repair.is_damaged_title(repaired), f"остались дефекты в {repaired!r}"
        assert privacy.residual_pii(repaired) == [], f"остаточные ПДн в {repaired!r}"


def test_p1_24_live_db_clean() -> None:
    try:
        from sqlalchemy import create_engine, text
        from app.config import settings

        dsn = settings.database_url.replace("postgresql+asyncpg://", "postgresql+psycopg2://")
        engine = create_engine(dsn, future=True, connect_args={"connect_timeout": 2})
        with engine.connect() as conn:
            rows = conn.execute(
                text(
                    "SELECT id, title FROM materials "
                    "WHERE moderation_status = 'approved'"
                )
            ).all()
    except Exception as exc:  # noqa: BLE001 — лёгкий CI без живой БД
        print(f"SKIP live_db_clean: БД недоступна ({type(exc).__name__})")
        return

    bad = [(mid, title, repair.is_damaged_title(title)) for mid, title in rows if repair.is_damaged_title(title)]
    assert not bad, f"остались битые approved-заголовки: {bad[:10]}"


CHECKS = [
    ("p3_01_no_gigachat", test_p3_01_no_gigachat_in_backend),
    ("p2_15_teacher_and_review", test_p2_15_teacher_and_review_sanitization),
    ("p2_15_og_and_error_message", test_p2_15_og_and_error_message),
    ("p1_24_title_repair_logic", test_p1_24_title_repair_logic),
    ("p1_24_live_db_clean", test_p1_24_live_db_clean),
]


def main() -> int:
    failed = 0
    for name, fn in CHECKS:
        try:
            fn()
        except Exception as exc:  # noqa: BLE001
            failed += 1
            print(f"FAIL {name}: {type(exc).__name__}: {exc}")
        else:
            print(f"OK   {name}")
    print(f"ИТОГ: {'OK' if not failed else 'FAIL'} ({len(CHECKS)} проверок)")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
