"""Тесты DiscoveryDecisionEngine & cloud_folder (Milestone 4C).

Запуск: `docker compose exec -T backend python -m tests.test_discovery_decisions_mai`
"""
from __future__ import annotations

import asyncio
from types import SimpleNamespace

from app.services import discovery_decisions, discovery_probes, source_commands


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


def test_foreign_uni_rejection() -> None:
    itmo = _candidate(
        "github",
        "stepan5024/itmo-ml-services",
        description="ML services project",
        size_kb=250,
        score=60,
    )
    v = discovery_decisions.DiscoveryDecisionEngine.evaluate_candidate(itmo, allow_ai=False)
    assert v["decision"] == "reject" and v["reason"] == "foreign_false_positive", v

    for slug in (
        "user/bmstu-labs",
        "user/мгту-конспекты",
        "user/mirea-oop",
        "user/hse-alg",
        "user/mipt-physics",
        "user/spbu-notes",
        "user/leti-labs",
    ):
        cand = _candidate("github", slug, description="Учебный курс", size_kb=100, score=65)
        res = discovery_decisions.DiscoveryDecisionEngine.evaluate_candidate(cand, allow_ai=False)
        assert res["decision"] == "reject" and res["reason"] == "foreign_false_positive", (slug, res)

    # Явная привязка к МАИ не должна резаться foreign-фильтром.
    mai_cross = _candidate(
        "github",
        "student/mai-m8o-notes",
        description="Конспекты МАИ, часть задач сравнима с bmstu",
        size_kb=150,
        score=70,
    )
    res_cross = discovery_decisions.DiscoveryDecisionEngine.evaluate_candidate(mai_cross, allow_ai=False)
    assert res_cross["decision"] == "approve", res_cross


def test_mai_group_codes_and_edu_keywords_pass() -> None:
    cases = [
        _candidate("github", "sharakha/m4o-306b-18", description="", size_kb=120, score=58),
        _candidate("github", "donoela/yukiyukiyooo-m9o-13", description="", size_kb=90, score=58),
        _candidate("github", "student/mai-oop-3", description="Лабораторная работа 3", size_kb=100, score=62),
        _candidate("github", "student/mai-varkt", description="Введение в специальность varkt", size_kb=80, score=62),
        _candidate("github", "student/m8o-112bv-25", description="Учебные работы", size_kb=150, score=65),
    ]
    for cand in cases:
        res = discovery_decisions.DiscoveryDecisionEngine.evaluate_candidate(cand, allow_ai=False)
        assert res["decision"] == "approve", (cand.identifier, res)

    # Проверка _AI_SYSTEM на упоминание чистого кода и шифров групп.
    assert "исходным кодом" in discovery_decisions._AI_SYSTEM
    assert "M8O" in discovery_decisions._AI_SYSTEM


def test_cloud_folder_gdrive_and_yandex_handling() -> None:
    orig_resolve = source_commands.resolve_public_ips

    def _fake_resolve(host: str, port: int | None = None) -> tuple[str, ...]:
        lower = str(host or "").strip().rstrip(".").lower()
        if lower in {"drive.google.com", "disk.yandex.ru", "yadi.sk"}:
            return ("93.184.215.14",)
        return orig_resolve(host, port)

    source_commands.resolve_public_ips = _fake_resolve  # type: ignore[assignment]
    try:
        gdrive_hi = _candidate(
            "cloud_folder",
            "https://drive.google.com/drive/folders/1AbCdEfGhIjKlMn",
            title="Лабы М8О ООП",
            url="https://drive.google.com/drive/folders/1AbCdEfGhIjKlMn",
            matched_markers=["м8о"],
            files=1,
            sample_files=["lab1.cpp"],
            score=60,
        )
        v_gd = discovery_decisions.DiscoveryDecisionEngine.evaluate_candidate(gdrive_hi, allow_ai=False)
        assert v_gd["decision"] == "approve", v_gd

        yd_hi = _candidate(
            "cloud_folder",
            "https://disk.yandex.ru/d/MaiFiles123",
            title="Материалы МАИ",
            url="https://disk.yandex.ru/d/MaiFiles123",
            matched_markers=["маи"],
            files=2,
            score=60,
        )
        v_yd = discovery_decisions.DiscoveryDecisionEngine.evaluate_candidate(yd_hi, allow_ai=False)
        assert v_yd["decision"] == "approve", v_yd

        # Пограничный cloud_folder (score < HIGH_CONFIDENCE_SCORE) идёт на check_http,
        # а _probe_gdrive возвращает has_files=True и autopilot НЕ сбрасывает его в rejected!
        gdrive_border = _candidate(
            "cloud_folder",
            "https://drive.google.com/drive/folders/1BorderlineFolder",
            title="МАИ архив",
            url="https://drive.google.com/drive/folders/1BorderlineFolder",
            matched_markers=["маи"],
            files=0,
            score=45,
        )
        v_border = discovery_decisions.DiscoveryDecisionEngine.evaluate_candidate(gdrive_border, allow_ai=False)
        assert v_border["decision"] == "check_http", v_border

        class _MockStreamResp:
            def __init__(self, status: int, body: str, url: str) -> None:
                self.status_code = status
                self._body = body.encode("utf-8")
                self.url = url
                self.headers = {}

            async def __aenter__(self):
                return self

            async def __aexit__(self, *a):
                return False

            async def aiter_bytes(self, _size: int = 8192):
                yield self._body

        class _MockGdriveClient:
            def __init__(self, **_kw) -> None:
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, *a):
                return False

            def stream(self, _method: str, url: str, **_kw):
                return _MockStreamResp(
                    200,
                    '<div class="flip-entry"><div class="flip-entry-title">lab1.cpp</div></div>',
                    url,
                )

        probe_res = asyncio.run(
            discovery_probes.DiscoveryProbeClient.check_site_availability(
                "https://drive.google.com/drive/folders/1BorderlineFolder",
                client_cls=_MockGdriveClient,
            )
        )
        assert probe_res["ok"] is True
        assert probe_res["signals"]["has_files"] is True
    finally:
        source_commands.resolve_public_ips = orig_resolve  # type: ignore[assignment]


CHECKS = [
    ("foreign_uni_rejection", test_foreign_uni_rejection),
    ("mai_group_codes_and_edu_keywords_pass", test_mai_group_codes_and_edu_keywords_pass),
    ("cloud_folder_gdrive_and_yandex_handling", test_cloud_folder_gdrive_and_yandex_handling),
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
