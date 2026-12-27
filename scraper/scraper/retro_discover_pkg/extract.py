"""Извлечение URL из текстов и строгая фильтрация находок для retro_discover."""
from __future__ import annotations

import re
from typing import Any, Iterable

URL_RE = re.compile(r"https?://[^\s<>\"'`()\[\]{}]+", re.IGNORECASE)
MAX_URL_LENGTH = 500


class UrlExtractor:
    """Извлекает и дедуплицирует учебные ссылки с контекстом."""

    @staticmethod
    def extract_urls(
        text: str, *, max_urls: int = 30, context_chars: int = 160
    ) -> list[tuple[str, str]]:
        """URL + контекст (±160 символов) из произвольного текста."""
        body = str(text or "")
        if not body.strip():
            return []
        found: list[tuple[str, str]] = []
        seen: set[str] = set()
        for match in URL_RE.finditer(body):
            raw = match.group(0).rstrip(".,;:!?)»\"'")
            if not raw or len(raw) > MAX_URL_LENGTH or raw in seen:
                continue
            seen.add(raw)
            context = body[max(0, match.start() - context_chars) : match.end() + context_chars]
            found.append((raw, " ".join(context.split())))
            if len(found) >= max(1, int(max_urls)):
                break
        return found

    @classmethod
    def collect(
        cls, texts: Iterable[tuple[str, str]], *, max_urls: int = 30
    ) -> dict[str, dict[str, Any]]:
        """Тексты `(источник, текст)` → уникальные ссылки с агрегированным контекстом."""
        from ..discovery import classify_discovery_url

        findings: dict[str, dict[str, Any]] = {}
        for source, text in texts or []:
            for url, context in cls.extract_urls(text, max_urls=max_urls):
                kind, identifier = classify_discovery_url(url)
                if not identifier:
                    continue
                bucket = findings.get(identifier)
                if bucket is None:
                    findings[identifier] = {
                        "kind": kind,
                        "identifier": identifier,
                        "url": url,
                        "context": context[:400],
                        "sources": [str(source)],
                    }
                    continue
                if str(source) not in bucket["sources"] and len(bucket["sources"]) < 5:
                    bucket["sources"].append(str(source))
                if len(bucket["context"]) < 400:
                    bucket["context"] = f"{bucket['context']} {context}"[:400]
        return findings

    @staticmethod
    def accept_finding(finding: dict[str, Any]) -> tuple[bool, str]:
        """Строгий фильтр находки: домен/SSRF/маркеры МАИ + учебные признаки."""
        from .. import discovery
        from ..tg_discovery import blacklist_hit, strict_tg_channel_filter
        from ..web_discovery import _MAI_MARKER_LABELS, _WEB_EDU_RE, strict_web_filter

        kind = str(finding.get("kind") or "")
        identifier = str(finding.get("identifier") or "")
        url = str(finding.get("url") or "")
        context = str(finding.get("context") or "")
        ok, reason = strict_web_filter(url)
        if not ok:
            return False, reason
        markers = discovery.marker_hits(context)
        has_mai = any(item in _MAI_MARKER_LABELS for item in markers)
        if kind == "telegram":
            handle = identifier.lstrip("@")
            allowed, why = strict_tg_channel_filter(
                title=context[:100] or handle, username=handle, about=context
            )
            if not allowed and why != "no_edu_markers":
                return False, why
            if blacklist_hit(context):
                return False, "blacklist"
            if not (has_mai or "mai" in handle or "маи" in handle):
                return False, "no_mai_markers"
            return True, "ok"
        if kind == "cloud_folder":
            return (True, "ok") if has_mai else (False, "no_mai_markers")
        if kind == "github":
            allowed, why = discovery.strict_github_filter(
                {"full_name": identifier, "description": context}
            )
            return (True, "ok") if allowed else (False, why)
        if kind == "website":
            if not has_mai:
                return False, "no_mai_markers"
            if not _WEB_EDU_RE.search(context):
                return False, "no_edu_markers"
            return True, "ok"
        return False, "unknown_kind"


def extract_urls_from_text(
    text: str, *, max_urls: int = 30, context_chars: int = 160
) -> list[tuple[str, str]]:
    return UrlExtractor.extract_urls(text, max_urls=max_urls, context_chars=context_chars)


def collect_links(
    texts: Iterable[tuple[str, str]], *, max_urls: int = 30
) -> dict[str, dict[str, Any]]:
    return UrlExtractor.collect(texts, max_urls=max_urls)


def _accept_finding(finding: dict[str, Any]) -> tuple[bool, str]:
    return UrlExtractor.accept_finding(finding)
