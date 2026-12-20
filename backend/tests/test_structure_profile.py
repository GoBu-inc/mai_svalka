"""Тесты Фазы 7A: структура МАИ, профиль и избранное.

Запуск:
    docker compose exec backend python -m tests.test_structure_profile
    docker compose exec backend python -m tests.test_structure_profile --live

Без `--live` — только чистые проверки (схемы, SQL-контракты, хелперы профиля),
без БД и сети. С `--live` — живой смоук новых эндпоинтов через HTTP.
"""
from __future__ import annotations

import argparse
import pathlib
import sys

import httpx

from app.schemas_structure import (
    FavoriteIn,
    FavoriteMutationOut,
    FavoritesOut,
    GroupOut,
    GroupSubjectDetailOut,
    GroupSubjectsOut,
    InstituteStructureOut,
    ProfileOut,
    ProfileUpdateIn,
)
from app.services.student_profile import profile_cache_suffix, profile_context_line

APP_DIR = pathlib.Path(__file__).resolve().parents[1] / "app"
BASE_URL = "http://127.0.0.1:8000"


def test_schemas_contract() -> None:
    """Ключевые поля ответов зафиксированы: фронтенд 7B будет на них опираться."""
    assert {
        "id",
        "number",
        "name",
        "kind",
        "is_active_schedule",
        "groups_count",
        "courses",
        "subjects_count",
        "teachers_count",
        "materials_count",
    } <= set(InstituteStructureOut.model_fields)

    group = GroupOut(
        id=1,
        code="М8О-101БВ-26",
        institute_id=8,
        institute_number=8,
        course=1,
        group_no="01",
        level="БВ",
        track_key="8-01-БВ",
    )
    assert group.code == "М8О-101БВ-26"
    assert group.form is None

    payload = GroupSubjectsOut(group=group, subjects=[], teachers_total=0)
    assert payload.model_dump()["group"]["track_key"] == "8-01-БВ"

    detail = GroupSubjectDetailOut(
        group=group,
        subject={"id": 5, "canonical_name": "Физика", "aliases": []},
        group_teachers=[],
        institute_teachers=[],
        relevant_materials=[],
        other_materials_count=0,
        other_materials=[],
    )
    assert detail.other_materials_count == 0

    assert set(FavoritesOut.model_fields) == {"groups", "subjects", "teachers", "materials"}
    assert set(ProfileOut.model_fields) == {"institute", "group", "course", "favorites"}


def test_profile_payload_validation() -> None:
    """`PUT /me/profile` требует либо group_id, либо institute_id + course."""
    empty = ProfileUpdateIn()
    assert empty.group_id is None and empty.institute_id is None
    by_group = ProfileUpdateIn(group_id=5)
    assert by_group.group_id == 5
    manual = ProfileUpdateIn(institute_id=8, course=3)
    assert (manual.institute_id, manual.course) == (8, 3)

    favorite = FavoriteIn(entity_type="group", entity_id=1)
    assert favorite.entity_type == "group"
    try:
        FavoriteIn(entity_type="hacker", entity_id=1)
    except ValueError:
        pass
    else:  # pragma: no cover - защита от регресса
        raise AssertionError("entity_type должен ограничиваться pattern")

    assert FavoriteMutationOut(ok=True, created=True).created is True


def test_profile_context_helpers() -> None:
    """В промпт уходит только институт и курс — без группы и ПДн."""
    assert profile_context_line(None) is None
    assert profile_context_line({"institute_number": 8, "course": 2}) == "Институт №8, 2 курс"
    assert profile_context_line({"institute_number": None, "course": 3}) == "3 курс"
    assert profile_context_line({"institute_number": 14, "course": None}) == "Институт №14"

    assert profile_cache_suffix(None) == ""
    assert profile_cache_suffix({"institute_id": 8, "course": 2}) == ":pi8:pc2"
    assert profile_cache_suffix({"institute_id": None, "course": None}) == ":pi0:pc0"


def test_structure_router_source() -> None:
    """SQL-контракты роутера: экранирование LIKE, счётчики, приоритеты материалов."""
    source = (APP_DIR / "routers" / "structure.py").read_text(encoding="utf-8")
    assert '@router.get("/institutes"' in source
    assert '@router.get("/groups"' in source
    assert '@router.get("/groups/{group_id}/subjects"' in source
    assert '@router.get("/groups/{group_id}/subjects/{subject_id}"' in source
    # Пользовательская подстрока проходит через escape_like (аудит P2-5).
    assert "contains_pattern" in source
    assert "ESCAPE '\\\\'" in source
    # Три уровня приоритета материалов + отдельный спойлер «другие институты».
    assert "priority <= 2" in source and "priority >= 3" in source
    # Никаких f-string в SQL с пользовательским вводом.
    assert 'f"SELECT' not in source


def test_profile_router_source() -> None:
    source = (APP_DIR / "routers" / "profile.py").read_text(encoding="utf-8")
    for route in (
        '@router.get("/profile"',
        '@router.put("/profile"',
        '@router.delete("/profile"',
        '@router.get("/favorites"',
        '@router.post("/favorites"',
        '@router.delete("/favorites/{entity_type}/{entity_id}"',
    ):
        assert route in source, route
    # Белый список сущностей: имя таблицы не приходит от пользователя.
    assert "_ENTITY_TABLES = {" in source
    assert "anon_profiles" in source and "anon_favorites" in source


def test_ai_soft_context_contract() -> None:
    """`/search/ai`: мягкий контекст не отсекает чужие материалы."""
    source = (APP_DIR / "routers" / "search.py").read_text(encoding="utf-8")
    assert "load_student_profile" in source
    assert "profile_cache_suffix(student_profile)" in source
    assert "student_context=profile_context_line(student_profile)" in source
    # Бонус маленький и не заменяет порог релевантности.
    assert "bonus += 0.03" in source and "bonus += 0.02" in source
    assert "AI_ANSWER_CACHE_VERSION" in source and "v6" in (
        APP_DIR / "services" / "ai_cache.py"
    ).read_text(encoding="utf-8")

    ai_source = (APP_DIR / "ai_service.py").read_text(encoding="utf-8")
    rag_source = (APP_DIR / "rag_prompts.py").read_text(encoding="utf-8")
    assert "student_context: str | None = None" in ai_source
    assert "student_context: str | None = None" in rag_source
    assert "Контекст студента" in rag_source


def live_checks() -> int:
    """Живой смоук: институты, поиск групп, предметы группы, профиль, избранное."""
    failures = 0

    def check(condition: bool, message: str) -> None:
        nonlocal failures
        if not condition:
            failures += 1
            print(f"FAIL {message}")

    with httpx.Client(base_url=BASE_URL, timeout=60) as client:
        response = client.get("/structure/institutes")
        check(response.status_code == 200, f"/structure/institutes: {response.status_code}")
        institutes = response.json() if response.status_code == 200 else []
        numbers = {item["number"] for item in institutes}
        check(14 in numbers, "нет Института №14")
        check(
            any(item["number"] == 12 and item["is_active_schedule"] is False for item in institutes),
            "И12 должен быть is_active_schedule=false",
        )

        response = client.get("/structure/groups", params={"q": "211", "limit": 5})
        check(response.status_code == 200, f"/structure/groups: {response.status_code}")
        groups = response.json().get("items", []) if response.status_code == 200 else []

        response = client.get("/structure/groups", params={"q": "%", "limit": 5})
        check(
            response.status_code == 200 and response.json()["total"] == 0,
            "q=% должен экранироваться и ничего не находить",
        )

        if groups:
            group_id = groups[0]["id"]
            response = client.get(f"/structure/groups/{group_id}/subjects")
            check(
                response.status_code == 200,
                f"/structure/groups/{group_id}/subjects: {response.status_code}",
            )
            subjects = response.json().get("subjects", []) if response.status_code == 200 else []
            if subjects:
                subject_id = subjects[0]["subject_id"]
                response = client.get(f"/structure/groups/{group_id}/subjects/{subject_id}")
                check(
                    response.status_code == 200,
                    f"детальный экран предмета: {response.status_code}",
                )
            response = client.get("/structure/groups/999999/subjects")
            check(response.status_code == 404, "несуществующая группа должна давать 404")

        response = client.get("/me/profile")
        check(response.status_code == 200, f"/me/profile: {response.status_code}")

        response = client.put("/me/profile", json={"institute_id": 8, "course": 2})
        check(response.status_code == 200, f"PUT /me/profile: {response.status_code}")
        if response.status_code == 200:
            payload = response.json()
            check(payload.get("course") == 2, "PUT /me/profile не сохранил курс")
            check(payload.get("group") is None, "ручной профиль не должен иметь группу")

        response = client.put("/me/profile", json={})
        check(response.status_code == 422, "пустой профиль должен давать 422")
        response = client.put("/me/profile", json={"group_id": 999999})
        check(response.status_code == 404, "несуществующая группа → 404")

        response = client.post(
            "/me/favorites", json={"entity_type": "material", "entity_id": 999999}
        )
        check(response.status_code == 404, "несуществующий материал → 404")

        response = client.post("/me/favorites", json={"entity_type": "subject", "entity_id": 5})
        check(response.status_code == 200, f"POST /me/favorites: {response.status_code}")
        if response.status_code == 200:
            created_first = response.json()["created"]
            response = client.post(
                "/me/favorites", json={"entity_type": "subject", "entity_id": 5}
            )
            check(
                response.status_code == 200 and response.json()["created"] is False,
                "повторное добавление должно быть идемпотентным",
            )
            check(created_first is True, "первое добавление должно создать запись")

        response = client.get("/me/favorites")
        check(response.status_code == 200, f"GET /me/favorites: {response.status_code}")
        if response.status_code == 200:
            subjects = response.json().get("subjects", [])
            check(any(item["id"] == 5 for item in subjects), "избранное не содержит subject 5")

        response = client.delete("/me/favorites/subject/5")
        check(
            response.status_code == 200 and response.json()["deleted"] is True,
            "DELETE /me/favorites/subject/5",
        )
        response = client.delete("/me/favorites/subject/5")
        check(
            response.status_code == 200 and response.json()["deleted"] is False,
            "повторное удаление должно быть идемпотентным",
        )
        response = client.delete("/me/favorites/bogus/5")
        check(response.status_code == 422, "неизвестный entity_type → 422")

        response = client.delete("/me/profile")
        check(response.status_code == 200, f"DELETE /me/profile: {response.status_code}")

    print("ИТОГ: OK" if failures == 0 else f"ИТОГ: {failures} FAIL")
    return failures


def main() -> int:
    test_schemas_contract()
    test_profile_payload_validation()
    test_profile_context_helpers()
    test_structure_router_source()
    test_profile_router_source()
    test_ai_soft_context_contract()
    print("ИТОГ: OK (6 проверок без сети)")

    parser = argparse.ArgumentParser()
    parser.add_argument("--live", action="store_true")
    args = parser.parse_args()
    if args.live:
        return 1 if live_checks() else 0
    return 0


if __name__ == "__main__":
    sys.exit(main())


