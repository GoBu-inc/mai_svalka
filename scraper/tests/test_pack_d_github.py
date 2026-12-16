"""Пакет D: GitHub — ETag/304, Git Trees фильтры, квоты, обход репо автора."""
from types import SimpleNamespace

import httpx

from scraper import discovery, repository
from scraper.adapters import github_mai
from scraper.adapters.github_mai import GithubApi, select_files


def _api_with(handler) -> tuple[GithubApi, httpx.Client]:
    client = httpx.Client(transport=httpx.MockTransport(handler))
    return GithubApi(client, token=""), client


def test_conditional_get_returns_304_and_keeps_etag() -> None:
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request.headers.get("if-none-match") or "")
        return httpx.Response(304, headers={"etag": '"etag-1"'})

    api, client = _api_with(handler)
    with client:
        status, data, etag = api.get_json_conditional(
            "https://api.github.com/repos/owner/repo", '"etag-1"'
        )
    assert status == 304 and data is None and etag == '"etag-1"'
    assert calls == ['"etag-1"'], "If-None-Match должен уходить в запросе"
    assert api.remaining == 60, "304 не тратит квоту"


def test_rate_limit_zero_is_soft_pause() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"full_name": "owner/repo"}, headers={"x-ratelimit-remaining": "0"})

    api, client = _api_with(handler)
    with client:
        assert api.get_json("https://api.github.com/repos/owner/repo") is not None
        assert api.remaining == 0
        assert api.get_json("https://api.github.com/repos/other/repo") is None
        status, data, _etag = api.get_json_conditional("https://api.github.com/repos/other/repo")
    assert status == 0 and data is None


def test_build_plan_skips_repo_on_304() -> None:
    class FakeApi:
        def __init__(self) -> None:
            self.conditional_calls = 0
            self.get_calls = 0

        def get_json(self, url, params=None):  # noqa: ANN001
            self.get_calls += 1
            return {}

        def get_json_conditional(self, url, etag="", params=None):  # noqa: ANN001
            self.conditional_calls += 1
            assert etag == '"cached-etag"'
            return 304, None, etag

    stats = github_mai.HarvestStats()
    cache = {
        "owner/repo": {
            "meta_etag": '"cached-etag"',
            "branch": "main",
            "files": [{"path": "labs/ЛР1.pdf", "sha": "abc", "kind": "document"}],
            "checked_at": 1e12,
        }
    }
    api = FakeApi()
    ctx = SimpleNamespace(
        rare_surnames=set(),
        institute_map={},
        institute_material_counts={},
        group_index=None,
    )
    plan = github_mai.build_plan(
        ctx,
        api,
        {"seed_repos": ["owner/repo"], "search_repositories": False},
        cache,
        max_repos=5,
        stats=stats,
    )
    assert plan == []
    assert api.conditional_calls == 1 and api.get_calls == 0
    assert stats.repos_resumed == 1
    assert any(item.get("decision") == "not_modified" for item in stats.decisions)


def test_select_files_ignores_garbage_directories() -> None:
    tree = [
        {"type": "blob", "path": "target/lecture.pdf", "size": 40_000},
        {"type": "blob", "path": "vendor/manual.pdf", "size": 40_000},
        {"type": "blob", "path": "node_modules/x.pdf", "size": 40_000},
        {"type": "blob", "path": "__pycache__/a.pdf", "size": 40_000},
        {"type": "blob", "path": "labs/ЛР1.pdf", "size": 40_000},
    ]
    selected = select_files(tree, {"max_files_per_repo": 10})
    assert [item["path"] for item in selected] == ["labs/ЛР1.pdf"]


def test_author_repos_and_discovery_candidates(monkeypatch) -> None:
    class FakeApi:
        def __init__(self) -> None:
            self.remaining = 10

        def get_json(self, url, params=None):  # noqa: ANN001
            if "/users/author1/repos" in url:
                return [
                    {
                        "full_name": "author1/MAI-M8O-labs",
                        "description": "лабораторные МАИ",
                        "fork": False,
                        "private": False,
                        "html_url": "https://github.com/author1/MAI-M8O-labs",
                    },
                    {"full_name": "author1/private", "fork": False, "private": True},
                    {"full_name": "author1/forked", "fork": True, "private": False},
                    {"full_name": "author1/unrelated-bot", "description": "telegram bot"},
                ]
            return {}

    repos = discovery.author_public_repos(FakeApi(), "author1")
    assert [item["full_name"] for item in repos] == ["author1/MAI-M8O-labs", "author1/unrelated-bot"]

    store: dict[str, dict] = {}

    def fake_get(identifier):
        return store.get(identifier)

    def fake_insert(payload):
        created = payload["identifier"] not in store
        item_id = len(store) + 1
        store[payload["identifier"]] = {"id": item_id, "status": "candidate"}
        return item_id, created

    monkeypatch.setattr(repository, "get_discovered_source", fake_get)
    monkeypatch.setattr(repository, "insert_discovered_source", fake_insert)
    proposals = discovery.propose_github_candidates(
        repos,
        discovered_from="github-author",
        known={"author1/known"},
        blacklisted={"author1/blocked"},
    )
    assert [item["identifier"] for item in proposals] == ["author1/mai-m8o-labs"]
    assert proposals[0]["status"] == "created"
