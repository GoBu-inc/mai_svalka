"""Фаза 18: прод-архитектура — быстрые unit-тесты без сети и LLM.

Запуск: `docker compose exec backend python -m tests.test_prod_architecture`
(или `pytest tests/test_prod_architecture.py -q`).

Проверяем:
* обрезку текста для `to_tsvector` (>1.5 МБ не валит PostgreSQL);
* порог `OCR_MAX_SCAN_PAGES=25` (текстовый слой — целиком, скан — первые 25 стр.);
* ограничение `heal_retry_count <= 3` (CHECK в БД + модель);
* парсинг команд `/add_tg`, `/add_github`, `/add_site` и запись конфигов;
* лимиты 100 МБ на загрузку и текст ответа бота про Bot API 20 МБ.
"""
from __future__ import annotations

import pathlib
import tempfile

from sqlalchemy import create_engine, text
from sqlalchemy.exc import IntegrityError

from app.config import settings
from app.services import image_ocr
from app.services.source_commands import (
    add_chat_id_to_file,
    add_handle_to_channels_yaml,
    parse_add_github,
    parse_add_site,
    parse_add_tg,
)
from app.services.tsvector import TSVECTOR_MAX_BYTES, trim_for_tsvector

APP_DIR = pathlib.Path(__file__).resolve().parents[1] / "app"


def _sync_url() -> str:
    return settings.database_url.replace(
        "postgresql+asyncpg://", "postgresql+psycopg2://"
    )


def check_tsvector_truncation() -> bool:
    ok = True
    big = ("Слово " + "Ё" * 3 + " ") * 140_000  # > 1.5 МБ UTF-8
    if len(big.encode("utf-8")) < 1_500_000:
        print("FAIL tsvector: тестовый текст меньше 1.5 МБ")
        ok = False
    trimmed = trim_for_tsvector(big)
    if len(trimmed.encode("utf-8")) > TSVECTOR_MAX_BYTES:
        print("FAIL tsvector: обрезка не сработала")
        ok = False
    if "\x00" in trim_for_tsvector("a\x00b"):
        print("FAIL tsvector: NUL-байт не удалён")
        ok = False
    engine = create_engine(_sync_url())
    try:
        with engine.connect() as conn:
            # Реальный PostgreSQL: 500 КБ текста проходят, лимит tsvector не срабатывает.
            result = conn.execute(
                text("SELECT to_tsvector('russian', :t) IS NOT NULL"),
                {"t": trimmed},
            ).scalar()
            if not result:
                print("FAIL tsvector: PostgreSQL не принял обрезанный текст")
                ok = False
    except Exception as exc:  # noqa: BLE001
        print(f"FAIL tsvector: {type(exc).__name__}: {exc}")
        ok = False
    finally:
        engine.dispose()
    return ok


def check_ocr_scan_threshold() -> bool:
    ok = True
    if settings.ocr_max_scan_pages != 25:
        print(f"FAIL OCR: ocr_max_scan_pages={settings.ocr_max_scan_pages}, ожидали 25")
        ok = False

    original_pages = image_ocr.extractors.extract_pdf_pages
    original_count = image_ocr.extractors.pdf_page_count
    original_convert = image_ocr.convert_from_bytes
    original_ocr = image_ocr.ocr_image
    calls: list[tuple[int, int]] = []

    class _FakeImage:
        def close(self) -> None:
            return None

    def fake_convert(_data, *, dpi=200, first_page=1, last_page=1):
        calls.append((int(first_page), int(last_page)))
        return [_FakeImage()]

    try:
        # 1) Скан без текстового слоя: 40 страниц → OCR только первых 25.
        image_ocr.extractors.extract_pdf_pages = lambda _data: [""] * 40
        image_ocr.extractors.pdf_page_count = lambda _data: 40
        image_ocr.convert_from_bytes = fake_convert
        image_ocr.ocr_image = lambda _image, lang="rus+eng": "лист"
        text_out, note = image_ocr.extract_pdf_text(
            b"%PDF-fake", max_pages=settings.ocr_max_scan_pages
        )
        if len(calls) != 25 or calls[0] != (1, 1) or calls[-1] != (25, 25):
            print(f"FAIL OCR: ожидали OCR 25 страниц, получили {len(calls)}")
            ok = False
        if "лист" not in text_out or not note:
            print("FAIL OCR: нет текста или пометки об усечении скана")
            ok = False
        calls.clear()

        # 2) PDF с текстовым слоем (100 страниц): извлекаем ВЕСЬ текст, без OCR.
        image_ocr.extractors.extract_pdf_pages = lambda _data: [
            f"Страница {i} " + "текст " * 40 for i in range(1, 101)
        ]
        text_full, note_full = image_ocr.extract_pdf_text(
            b"%PDF-fake", max_pages=settings.ocr_max_scan_pages
        )
        if calls:
            print("FAIL OCR: при текстовом слое OCR вызываться не должен")
            ok = False
        if "Страница 100" not in text_full or note_full is not None:
            print("FAIL OCR: текстовый слой должен извлекаться целиком")
            ok = False
    except Exception as exc:  # noqa: BLE001
        print(f"FAIL OCR: {type(exc).__name__}: {exc}")
        ok = False
    finally:
        image_ocr.extractors.extract_pdf_pages = original_pages
        image_ocr.extractors.pdf_page_count = original_count
        image_ocr.convert_from_bytes = original_convert
        image_ocr.ocr_image = original_ocr
    return ok


def check_heal_retry_limit() -> bool:
    ok = True
    from app.models import Material

    constraints = {c.name for c in Material.__table__.constraints if c.name}
    if "ck_materials_heal_retry" not in constraints:
        print("FAIL heal_retry: нет CHECK-констрейнта в модели Material")
        ok = False
    engine = create_engine(_sync_url())
    try:
        with engine.connect() as conn:
            has_constraint = conn.execute(
                text(
                    "SELECT count(*) FROM information_schema.table_constraints "
                    "WHERE table_name = 'materials' "
                    "AND constraint_name = 'ck_materials_heal_retry'"
                )
            ).scalar_one()
            if not has_constraint:
                print("FAIL heal_retry: CHECK-констрейнта нет в БД (нужна миграция)")
                ok = False
        rejected = False
        material_id = None
        before = None
        try:
            with engine.begin() as conn:
                # Фаза 24 (P3): негативная проверка изолирована от рабочей БД:
                # * `SET LOCAL log_min_messages = 'panic'` глушит строку `ERROR ... ck_materials_heal_retry`
                #   в логе `db` (она путала ночной аудит);
                # * транзакция всё равно откатывается — ни одна строка не меняется
                #   (проверяется контрольным SELECT ниже).
                conn.execute(text("SET LOCAL log_min_messages = 'panic'"))
                material_id = conn.execute(
                    text("SELECT min(id) FROM materials")
                ).scalar_one()
                before = conn.execute(
                    text("SELECT heal_retry_count FROM materials WHERE id = :id"),
                    {"id": material_id},
                ).scalar_one()
                conn.execute(
                    text("UPDATE materials SET heal_retry_count = 4 WHERE id = :id"),
                    {"id": material_id},
                )
        except IntegrityError:
            rejected = True  # транзакция откатилась автоматически
        except Exception as exc:  # noqa: BLE001
            print(f"FAIL heal_retry: {type(exc).__name__}: {exc}")
            ok = False
        if not rejected and ok:
            print("FAIL heal_retry: значение 4 не отклонено CHECK-констрейнтом")
            ok = False
        if rejected and material_id is not None:
            with engine.connect() as conn:
                after = conn.execute(
                    text("SELECT heal_retry_count FROM materials WHERE id = :id"),
                    {"id": material_id},
                ).scalar_one()
            if after != before:
                print(f"FAIL heal_retry: тест изменил рабочую БД ({before!r} → {after!r})")
                ok = False
    except Exception as exc:  # noqa: BLE001
        print(f"FAIL heal_retry: {type(exc).__name__}: {exc}")
        ok = False
    finally:
        engine.dispose()
    return ok


def check_source_command_parsing() -> bool:
    ok = True
    cases_tg = [
        ("@Mai_Konspekty", "public", "@mai_konspekty", ""),
        ("t.me/mai_labs", "public", "@mai_labs", ""),
        ("https://t.me/Exam_Chat/", "public", "@exam_chat", ""),
        ("-1003505936948", "private", "-1003505936948", ""),
        ("t.me/+Invite", "", "", "error"),
        ("", "", "", "error"),
    ]
    for raw, kind, value, error in cases_tg:
        got_kind, got_value, got_error = parse_add_tg(raw)
        if (got_kind, got_value) != (kind, value) or bool(got_error) != bool(error):
            print(f"FAIL /add_tg({raw!r}) → {(got_kind, got_value, got_error)}")
            ok = False

    if parse_add_github("https://github.com/vitosotdihaet/mai-labs.git")[0] != "vitosotdihaet/mai-labs":
        print("FAIL /add_github URL не нормализован")
        ok = False
    if parse_add_github("owner/repo")[0] != "owner/repo":
        print("FAIL /add_github owner/repo")
        ok = False
    if not parse_add_github("not a repo")[1]:
        print("FAIL /add_github мусор должен отклоняться")
        ok = False

    if parse_add_site("mai.ru/materials/")[0] != "https://mai.ru/materials":
        print(f"FAIL /add_site: {parse_add_site('mai.ru/materials/')}")
        ok = False
    if not parse_add_site("ftp://bad")[1]:
        print("FAIL /add_site: ftp должен отклоняться")
        ok = False
    # Фаза 24 (SSRF-защита `/add_site`): локальные/приватные/служебные хосты.
    for bad_site in (
        "http://192.168.1.10/materials",
        "http://10.0.0.5/",
        "http://172.16.5.4/",
        "http://169.254.169.254/latest/meta-data",
        "http://127.0.0.1:8000/",
        "http://localhost/admin",
        "http://[::1]/",
        "http://printer.local/",
        "http://api.internal/",
        "http://2130706433/",
        "http://minio:9000/bucket",
    ):
        if not parse_add_site(bad_site)[1]:
            print(f"FAIL /add_site: SSRF-адрес {bad_site!r} должен отклоняться")
            ok = False

    with tempfile.TemporaryDirectory() as tmp:
        yaml_path = pathlib.Path(tmp) / "tg_channels.yaml"
        yaml_path.write_text(
            'seeds: []\napproved:\n  - "@mai_konspekty_pmi"\n', encoding="utf-8"
        )
        first = add_handle_to_channels_yaml(yaml_path, "@new_channel")
        second = add_handle_to_channels_yaml(yaml_path, "new_channel")
        content = yaml_path.read_text(encoding="utf-8")
        if not first or second or content.count("@new_channel") != 1:
            print("FAIL add_handle: запись в tg_channels.yaml не идемпотентна")
            ok = False
        chats_path = pathlib.Path(tmp) / "tg_chats.txt"
        if not add_chat_id_to_file(chats_path, "-1003505936948"):
            print("FAIL add_chat_id: первый insert не сработал")
            ok = False
        if add_chat_id_to_file(chats_path, "-1003505936948"):
            print("FAIL add_chat_id: повторный insert не идемпотентен")
            ok = False

    bot_source = (APP_DIR / "bot.py").read_text(encoding="utf-8") + "\n" + "\n".join(
        p.read_text(encoding="utf-8") for p in sorted((APP_DIR / "bot_routers").glob("*.py"))
    )
    for marker in ('Command("add_tg")', 'Command("add_github")', 'Command("add_site")'):
        if marker not in bot_source:
            print(f"FAIL bot: нет обработчика {marker}")
            ok = False
    if "/upload" not in bot_source or "MAX_UPLOAD_MB" not in bot_source:
        print("FAIL bot: нет ответа про веб-форму /upload и лимит 100 МБ")
        ok = False
    return ok


def check_limits_100mb() -> bool:
    ok = True
    if settings.max_upload_mb != 100:
        print(f"FAIL MAX_UPLOAD_MB: {settings.max_upload_mb} != 100")
        ok = False
    if settings.ugc_max_file_mb != 100:
        print(f"FAIL UGC_MAX_FILE_MB: {settings.ugc_max_file_mb} != 100")
        ok = False
    worker_source = "\n".join(
        p.read_text(encoding="utf-8") for p in sorted(APP_DIR.glob("worker*.py"))
    )
    if "task_default_queue=\"high\"" not in worker_source:
        print("FAIL worker: очередь high не настроена")
        ok = False
    ingest_source = (APP_DIR / "routers" / "ingest.py").read_text(encoding="utf-8")
    if 'queue="bulk"' not in ingest_source and 'task_queue="bulk"' not in ingest_source:
        print("FAIL ingest: scraper не отправляется в очередь bulk")
        ok = False
    return ok


def main() -> int:
    results = {
        "tsvector_truncation": check_tsvector_truncation(),
        "ocr_scan_threshold": check_ocr_scan_threshold(),
        "heal_retry_limit": check_heal_retry_limit(),
        "source_commands": check_source_command_parsing(),
        "limits_100mb": check_limits_100mb(),
    }
    for name, passed in results.items():
        print(f"{'OK  ' if passed else 'FAIL'} {name}")
    ok = all(results.values())
    print(f"ИТОГ: {'OK' if ok else 'FAIL'} ({len(results)} проверок)")
    return 0 if ok else 2


if __name__ == "__main__":
    raise SystemExit(main())

