"""Пакет F1: автопилот источников/модерации, анти-мусорные заголовки, XFF.

Запуск: `docker compose exec -T backend python -m tests.test_packf_autopilot`

Юнит-часть не ходит в сеть и не вызывает DeepSeek (LLM/Vision строго на моках).
Живая часть (жалоба `broken_file`) сама убирает за собой БД/MinIO.
"""
from __future__ import annotations

import asyncio
import uuid
from pathlib import Path
from types import SimpleNamespace

from app.config import settings
from app.db import SessionLocal
from app.services import (
    censorship as censor,
    discovery_autopilot,
    forum_moderation,
    title_quality,
    ugc_audit,
)
from app.services import reports_service
from app.services.rate_limit import client_ip
from app.services.title_quality import (
    clean_broken_title,
    is_broken_title,
    is_garbage_or_broken_title,
    is_garbage_title,
)

APP_DIR = Path(__file__).resolve().parents[1] / "app"

def _repo_root() -> Path | None:
    """Корень репозитория (в CI/локально), если он доступен из процесса теста."""
    for candidate in (Path(__file__).resolve().parents[2], Path(__file__).resolve().parents[1]):
        if (candidate / "deploy" / "Caddyfile").is_file():
            return candidate
    return None


def test_title_quality() -> None:
    assert is_garbage_title("EdF 'rii2s*9'sa+egF ii")
    assert is_garbage_or_broken_title("F 8gE ti8fEbo(Lt")
    broken = (
        "Список вопросов к экзамену по математическому анализу за",
        "Минимальный список вопросов по (на уровне формулировок)",
        "Московский государственный университет им. М.В",
    )
    for title in broken:
        assert is_broken_title(title), title
    assert (
        clean_broken_title(broken[0])
        == "Список вопросов к экзамену по математическому анализу"
    )
    assert (
        clean_broken_title(broken[1])
        == "Минимальный список вопросов (на уровне формулировок)"
    )
    assert clean_broken_title(broken[2]) == "Московский государственный университет"
    # Легитимные заголовки (формулы, чертежи, фото-маркеры) не флагуются.
    for title in (
        "Конспект лекций по физике",
        "Лабораторная работа №5 (Python)",
        "U(x, t) = exp( 0.5t) \\cdot sin(x)",
        "Чертежи деталей: (04.1.023.001) и Е (04.1.023.002)",
        "№6. СЛАУ: фср [Фото, 3 стр.]",
        "(PDF, 1 курс) [Фото]",
        "C++ Lab 3",
    ):
        assert not is_garbage_or_broken_title(title), title


def test_subject_matcher_no_generic_alias() -> None:
    from app.seeds.fix_library_quality import SubjectMatcher

    matcher = SubjectMatcher(
        [
            {
                "id": 21,
                "canonical_name": "Материаловедение",
                "aliases": ["материаловедение", "материалы"],
                "institute_id": 9,
                "institute_number": 9,
            },
            {
                "id": 1,
                "canonical_name": "Математический анализ",
                "aliases": ["матан"],
                "institute_id": 3,
                "institute_number": 3,
            },
        ]
    )
    # Живой баг: топик «Учебные материалы» больше не даёт «Материаловедение».
    for text in (
        "Учебные материалы",
        "EdF 'rii2s*9'sa+egF ii",
        "Лабораторная работа по программированию",
        "Материалы к экзамену",
    ):
        found = matcher.match(text)
        assert not found or int(found["id"]) != 21, text
    matched = matcher.match("Конспект по материаловедению")
    assert matched is not None and int(matched["id"]) == 21
    assert matcher.match("шпоры матан")["id"] == 1


def _candidate(source_type: str, identifier: str, **preview) -> SimpleNamespace:
    title = preview.pop("title", identifier)
    return SimpleNamespace(
        id=1,
        source_type=source_type,
        identifier=identifier,
        title=title,
        url=preview.pop("url", ""),
        score=preview.pop("score", 60),
        preview_meta=preview,
    )


def test_discovery_autopilot_decisions() -> None:
    # Иностранные ложные срабатывания — жёсткий auto:filter.
    foreign = _candidate(
        "github",
        "balajivis/mai-strategy-architect-labs",
        description="Modern AI Pro · Level 6a (AI Strategy Architect) kit",
        size_kb=69,
        score=57,
    )
    verdict = discovery_autopilot.evaluate_candidate(foreign, allow_ai=False)
    assert verdict["decision"] == "reject" and verdict["decided_by"] == "auto:filter"
    assert verdict["reason"] == "foreign_false_positive"

    # Высокая уверенность: строгие маркеры МАИ + учебные слова + score.
    good = _candidate(
        "github",
        "student/MAI-M8O-labs",
        title="student/MAI-M8O-labs",
        description="Лабораторные работы МАИ, 8 институт",
        size_kb=120,
        score=71,
    )
    verdict = discovery_autopilot.evaluate_candidate(good, allow_ai=False)
    assert verdict["decision"] == "approve"
    assert verdict["decided_by"] == "auto:high_confidence"

    # Пустой репозиторий — отказ.
    empty = _candidate(
        "github",
        "levkorr/mai_course1_python_lab4",
        description="МАИ лабораторная",
        size_kb=0,
        score=57,
    )
    assert discovery_autopilot.evaluate_candidate(empty, allow_ai=False)["decision"] == "reject"

    # Без маркеров МАИ — отказ.
    no_markers = _candidate("github", "mimkakek/mailabs", description="", size_kb=500, score=40)
    verdict = discovery_autopilot.evaluate_candidate(no_markers, allow_ai=False)
    assert verdict["decision"] == "reject" and verdict["reason"] == "no_mai_markers"

    # Пограничная зона: только маркер mai без учебных слов → ждёт AI-бюджет.
    borderline = _candidate(
        "github", "kirillbel/mai-cuda-cp", description="", size_kb=1027, score=57
    )
    verdict = discovery_autopilot.evaluate_candidate(borderline, allow_ai=False)
    assert verdict["decision"] == "wait"

    # Сайт/облако: SSRF-адрес отклоняется без сети.
    ssrf = _candidate(
        "website",
        "http://127.0.0.1/admin",
        title="сайт МАИ",
        url="http://127.0.0.1/admin",
        matched_markers=["маи"],
        score=70,
    )
    verdict = discovery_autopilot.evaluate_candidate(ssrf, allow_ai=False)
    assert verdict["decision"] == "reject" and "ssrf" in verdict["reason"]


def test_discovery_post_check_verdict() -> None:
    assert discovery_autopilot.post_check_verdict({"runs": 0, "items": 0})[0] == "wait"
    assert (
        discovery_autopilot.post_check_verdict(
            {"runs": 2, "items": 5, "approved_materials": 0, "rejected": 5}
        )[0]
        == "fail"
    )
    assert (
        discovery_autopilot.post_check_verdict(
            {"runs": 3, "items": 10, "approved_materials": 1, "rejected": 9}
        )[0]
        == "fail"
    )
    assert (
        discovery_autopilot.post_check_verdict(
            {"runs": 3, "items": 10, "approved_materials": 8, "rejected": 1}
        )[0]
        == "ok"
    )


def test_forum_and_ugc_policy() -> None:
    assert censor.is_safe_link_host("mai.ru") and censor.is_safe_link_host("cdn.mai.ru")
    assert censor.is_safe_link_host("docs.google.com")
    assert not censor.is_safe_link_host("bit.ly")
    links = censor.classify_links("см. https://bit.ly/x и https://mai.ru/study")
    assert links["shorteners"] == ["bit.ly"] and links["safe"] == ["mai.ru"]
    assert forum_moderation.spam_heuristics("купить диплом https://shop.example.com")
    # UGC-аудит: ПДн маскируются, запрещёнка отклоняется без LLM.
    masked, found = ugc_audit.mask_pii("звоните +7 916 123-45-67, почта a.b@example.com")
    assert "phone" in found and "email" in found
    assert "+7" not in masked and "a.b@example.com" not in masked
    hard = ugc_audit.audit_ugc(1, title="порно 18+", description="", text="", filename="x.pdf")
    assert hard["verdict"] == "reject" and hard["ai"] is False
    # LLM строго на моке: бюджет исчерпан → pending (доберёт autoheal).
    original = ugc_audit._ai_audit
    try:
        ugc_audit._ai_audit = lambda *a, **k: None  # type: ignore[assignment]
        pending = ugc_audit.audit_ugc(
            2, title="Конспект лекций", description="", text="текст", filename="x.pdf"
        )
        assert pending["verdict"] == "pending"
        ugc_audit._ai_audit = lambda *a, **k: {  # type: ignore[assignment]
            "educational": True,
            "title": "Конспект лекций по физике",
            "subject": "Физика",
            "reason": "учебный конспект",
        }
        approved = ugc_audit.audit_ugc(
            3, title="EdF 'rii2s*9'sa+egF ii", description="", text="текст", filename="x.pdf"
        )
        assert approved["verdict"] == "approve"
        assert approved["title"] == "Конспект лекций по физике"
        assert approved["subject"] == "Физика"
    finally:
        ugc_audit._ai_audit = original  # type: ignore[assignment]


def test_xff_spoofing_protection() -> None:
    # Доверенный прокси (docker-сеть): берём ПРАВЫЙ адрес — подделанный префикс
    # «1.2.3.4, реальный» не обходит per-IP лимиты.
    request = SimpleNamespace(
        client=SimpleNamespace(host="172.18.0.5"),
        headers={"x-forwarded-for": "1.2.3.4, 203.0.113.9"},
    )
    assert client_ip(request) == "203.0.113.9"
    # Не доверенный пир: XFF игнорируется полностью.
    direct = SimpleNamespace(
        client=SimpleNamespace(host="203.0.113.50"),
        headers={"x-forwarded-for": "1.2.3.4"},
    )
    assert client_ip(direct) == "203.0.113.50"
    root = _repo_root()
    if root is None:
        print("SKIP caddy_xff: корень репозитория не смонтирован в контейнер")
        return
    caddy = (root / "deploy" / "Caddyfile").read_text(encoding="utf-8")
    assert "header_up X-Forwarded-For {remote_host}" in caddy


def test_nonroot_dockerfiles() -> None:
    root = _repo_root()
    if root is None:
        print("SKIP nonroot_dockerfiles: корень репозитория не смонтирован в контейнер")
        return
    backend_dockerfile = (root / "backend" / "Dockerfile").read_text(encoding="utf-8")
    scraper_dockerfile = (root / "scraper" / "Dockerfile").read_text(encoding="utf-8")
    for text in (backend_dockerfile, scraper_dockerfile):
        assert "useradd" in text and "--uid 10001" in text and "USER app" in text
        assert "chown -R app:app" in text
    assert "/home/app/.cache/huggingface" in backend_dockerfile
    assert "/scraper/seed" in backend_dockerfile and "/scraper/.state" in backend_dockerfile
    assert "/staging" in scraper_dockerfile and "/app/.state" in scraper_dockerfile


_MATERIAL_INSERT_SQL = (
    "INSERT INTO materials (title, description, discipline, institute, teacher, tags, "
    "score, views, downloads, status, moderation_status, type, uploader_kind, "
    "created_at, updated_at) VALUES (:title, '', '', '', '', '{}', 0, 0, 0, "
    "'ready', 'approved', 'other', 'test', now(), now()) RETURNING id"
)


async def _reports_broken_file_scenario() -> dict[str, bool]:
    from sqlalchemy import text

    from app import storage
    from app.models import UserReport

    checks: dict[str, bool] = {}
    key = f"tests/packf-broken-{uuid.uuid4().hex}.txt"
    storage.upload(key, b"file that will be deleted from minio", "text/plain")
    key2 = f"tests/packf-ok-{uuid.uuid4().hex}.txt"
    material_id = 0
    ok_material = 0
    try:
        async with SessionLocal() as db:
            material_id = int(
                (
                    await db.execute(
                        text(_MATERIAL_INSERT_SQL), {"title": "QA-PackF broken file"}
                    )
                ).scalar_one()
            )
            await db.execute(
                text(
                    "INSERT INTO material_files (material_id, filename, storage_key, size, "
                    "mime_type, file_hash) VALUES (:m, 'broken.txt', :k, 10, 'text/plain', :h)"
                ),
                {"m": material_id, "k": key, "h": uuid.uuid4().hex + uuid.uuid4().hex},
            )
            await db.commit()
        # Объект удаляем из MinIO ДО жалобы → жалоба должна его «поймать».
        storage.remove(key)
        async with SessionLocal() as db:
            report = UserReport(
                kind="material_report",
                material_id=material_id,
                category="broken_file",
                description="файл не открывается",
                reporter_key="rk:packf-broken",
                status="open",
            )
            db.add(report)
            await db.flush()
            await reports_service.triage_report(db, report)
            await db.commit()
            await db.refresh(report)
            checks["broken_auto_quarantined"] = report.status == "auto_quarantined"
            status_row = (
                await db.execute(
                    text("SELECT moderation_status FROM materials WHERE id = :m"),
                    {"m": material_id},
                )
            ).scalar_one()
            checks["broken_material_hidden"] = status_row == "pending"
        # Живой объект: жалоба закрывается автоматически (файл на месте).
        storage.upload(key2, b"real file is alive", "text/plain")
        async with SessionLocal() as db:
            ok_material = int(
                (
                    await db.execute(
                        text(_MATERIAL_INSERT_SQL), {"title": "QA-PackF ok file"}
                    )
                ).scalar_one()
            )
            await db.execute(
                text(
                    "INSERT INTO material_files (material_id, filename, storage_key, size, "
                    "mime_type, file_hash) VALUES (:m, 'ok.txt', :k, :s, 'text/plain', :h)"
                ),
                {
                    "m": ok_material,
                    "k": key2,
                    "s": len(b"real file is alive"),
                    "h": uuid.uuid4().hex + uuid.uuid4().hex,
                },
            )
            await db.commit()
        async with SessionLocal() as db:
            report = UserReport(
                kind="material_report",
                material_id=ok_material,
                category="broken_file",
                description="кажется пустой",
                reporter_key="rk:packf-ok",
                status="open",
            )
            db.add(report)
            await db.flush()
            await reports_service.triage_report(db, report)
            await db.commit()
            await db.refresh(report)
            checks["ok_file_auto_dismissed"] = report.status == "dismissed"
            ok_status = (
                await db.execute(
                    text("SELECT moderation_status FROM materials WHERE id = :m"),
                    {"m": ok_material},
                )
            ).scalar_one()
            checks["ok_material_stays_approved"] = ok_status == "approved"
    finally:
        async with SessionLocal() as db:
            await db.execute(
                text(
                    "DELETE FROM user_reports WHERE reporter_key IN "
                    "('rk:packf-ok', 'rk:packf-broken')"
                )
            )
            for mid in (material_id, ok_material):
                if not mid:
                    continue
                await db.execute(
                    text("DELETE FROM material_files WHERE material_id = :m"), {"m": mid}
                )
                await db.execute(text("DELETE FROM materials WHERE id = :m"), {"m": mid})
            await db.commit()
        for cleanup_key in (key, key2):
            try:
                storage.remove(cleanup_key)
            except Exception:  # noqa: BLE001 — объекта уже может не быть
                pass
    return checks


def test_reports_broken_file_live() -> None:
    checks = asyncio.run(_reports_broken_file_scenario())
    failed = [name for name, ok in checks.items() if not ok]
    assert not failed, f"жалоба broken_file: {failed} {checks}"


CHECKS = [
    ("title_quality", test_title_quality),
    ("subject_matcher_no_generic_alias", test_subject_matcher_no_generic_alias),
    ("discovery_autopilot_decisions", test_discovery_autopilot_decisions),
    ("discovery_post_check_verdict", test_discovery_post_check_verdict),
    ("forum_and_ugc_policy", test_forum_and_ugc_policy),
    ("xff_spoofing_protection", test_xff_spoofing_protection),
    ("nonroot_dockerfiles", test_nonroot_dockerfiles),
    ("reports_broken_file_live", test_reports_broken_file_live),
]


def main() -> int:
    failed = 0
    for name, check in CHECKS:
        try:
            check()
        except AssertionError as exc:
            failed += 1
            print(f"FAIL {name}: {exc}")
        except Exception as exc:  # noqa: BLE001
            failed += 1
            print(f"FAIL {name}: {type(exc).__name__}: {exc}")
        else:
            print(f"OK   {name}")
    print(f"ИТОГ: {'OK' if not failed else 'FAIL'} ({len(CHECKS)} проверок)")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())