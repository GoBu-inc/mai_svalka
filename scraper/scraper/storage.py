"""Минимальный S3-клиент для удаления объектов MinIO — без зависимости `minio`.

Scraper намеренно лёгкий (без `minio`/`boto3`/ML), поэтому DELETE-запрос к
S3-совместимому хранилищу подписывается вручную (AWS Signature V4) стандартной
библиотекой. Используется только для очистки тестовых материалов `selftest`/CLI.
"""
from __future__ import annotations

import hashlib
import hmac
import os
from datetime import datetime, timezone
from typing import Any
from urllib.parse import quote, urlsplit
from xml.etree import ElementTree as ET

import httpx

from .logging_setup import get_logger

logger = get_logger("storage")

REGION = (os.getenv("MINIO_REGION") or "us-east-1").strip()
EMPTY_SHA256 = hashlib.sha256(b"").hexdigest()


def _config() -> tuple[str, str, str, str] | None:
    """(scheme, host, access_key, secret_key) из env или None, если не настроено."""
    raw = (os.getenv("MINIO_ENDPOINT") or "").strip()
    access = (os.getenv("MINIO_ACCESS_KEY") or "").strip()
    secret = (os.getenv("MINIO_SECRET_KEY") or "").strip()
    if not raw or not access or not secret:
        return None
    if raw.startswith(("http://", "https://")):
        parts = urlsplit(raw)
        scheme = parts.scheme or "http"
        host = parts.netloc or parts.path
    else:
        scheme, host = "http", raw
    return scheme, host.rstrip("/"), access, secret


def bucket() -> str:
    return (os.getenv("MINIO_BUCKET") or "materials").strip() or "materials"


def _uri_encode(value: str) -> str:
    return quote(value, safe="-_.~")


def _hmac(key: bytes, message: str) -> bytes:
    return hmac.new(key, message.encode("utf-8"), hashlib.sha256).digest()


def _canonical_query(params: dict[str, str] | None) -> str:
    """Отсортированная и percent-encoded query-строка (требование SigV4)."""
    if not params:
        return ""
    items = sorted((_uri_encode(str(k)), _uri_encode(str(v))) for k, v in params.items())
    return "&".join(f"{key}={value}" for key, value in items)


def _sign(
    method: str,
    canonical_uri: str,
    query: str,
    payload_hash: str,
    *,
    config: tuple[str, str, str, str],
) -> tuple[str, dict[str, str]]:
    """Подписывает запрос AWS SigV4; возвращает (url, headers)."""
    scheme, host, access, secret = config
    now = datetime.now(timezone.utc)
    amz_date = now.strftime("%Y%m%dT%H%M%SZ")
    date_stamp = now.strftime("%Y%m%d")
    scope = f"{date_stamp}/{REGION}/s3/aws4_request"

    canonical_headers = (
        f"host:{host}\nx-amz-content-sha256:{payload_hash}\nx-amz-date:{amz_date}\n"
    )
    signed_headers = "host;x-amz-content-sha256;x-amz-date"
    canonical_request = "\n".join(
        [method, canonical_uri, query, canonical_headers, signed_headers, payload_hash]
    )
    string_to_sign = "\n".join(
        [
            "AWS4-HMAC-SHA256",
            amz_date,
            scope,
            hashlib.sha256(canonical_request.encode("utf-8")).hexdigest(),
        ]
    )
    key_date = _hmac(f"AWS4{secret}".encode("utf-8"), date_stamp)
    key_region = _hmac(key_date, REGION)
    key_service = _hmac(key_region, "s3")
    key_signing = _hmac(key_service, "aws4_request")
    signature = hmac.new(
        key_signing, string_to_sign.encode("utf-8"), hashlib.sha256
    ).hexdigest()

    headers = {
        "Host": host,
        "x-amz-content-sha256": payload_hash,
        "x-amz-date": amz_date,
        "Authorization": (
            f"AWS4-HMAC-SHA256 Credential={access}/{scope}, "
            f"SignedHeaders={signed_headers}, Signature={signature}"
        ),
    }
    url = f"{scheme}://{host}{canonical_uri}"
    if query:
        url = f"{url}?{query}"
    return url, headers



def delete_object(key: str) -> bool:
    """Удаляет объект из bucket. True — удалён (или уже отсутствовал).

    Ошибки сети/прав доступа не бросаются: возвращается False и пишется предупреждение —
    очистка тестового мусора не должна ломать `selftest`.
    """
    target = (key or "").strip().lstrip("/")
    if not target:
        return False

    config = _config()
    if config is None:
        logger.warning("MINIO_* не заданы — объект %s не удалён", target)
        return False

    canonical_uri = "/" + "/".join(
        [_uri_encode(bucket()), *(_uri_encode(part) for part in target.split("/"))]
    )
    url, headers = _sign("DELETE", canonical_uri, "", EMPTY_SHA256, config=config)
    try:
        with httpx.Client(timeout=20) as client:
            response = client.request("DELETE", url, headers=headers)
    except httpx.HTTPError as exc:
        logger.warning("MinIO недоступен при удалении %s: %s", target, exc)
        return False

    if response.status_code in (200, 204, 404):
        logger.info("Объект MinIO удалён: %s", target)
        return True
    logger.warning(
        "MinIO отказал в удалении %s: HTTP %s %s",
        target,
        response.status_code,
        (response.text or "")[:200],
    )
    return False


def download_object(key: str) -> bytes | None:
    """Скачивает объект из bucket (SigV4 GET). None — ошибка сети/прав/404."""
    target = (key or "").strip().lstrip("/")
    if not target:
        return None
    config = _config()
    if config is None:
        logger.warning("MINIO_* не заданы — объект %s не скачан", target)
        return None
    canonical_uri = "/" + "/".join(
        [_uri_encode(bucket()), *(_uri_encode(part) for part in target.split("/"))]
    )
    url, headers = _sign("GET", canonical_uri, "", EMPTY_SHA256, config=config)
    try:
        with httpx.Client(timeout=60, follow_redirects=True) as client:
            response = client.get(url, headers=headers)
    except httpx.HTTPError as exc:
        logger.warning("MinIO недоступен при скачивании %s: %s", target, exc)
        return None
    if response.status_code != 200:
        logger.warning(
            "MinIO отказал в скачивании %s: HTTP %s", target, response.status_code
        )
        return None
    return response.content


def _parse_list_response(xml_text: str) -> tuple[list[dict[str, Any]], str | None]:
    """Разбирает `ListBucketResult` (namespace S3 2006-03-01)."""
    ns = {"s3": "http://s3.amazonaws.com/doc/2006-03-01/"}
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError:
        logger.warning("MinIO вернул невалидный XML при листинге")
        return [], None
    items: list[dict[str, Any]] = []
    for node in root.findall("s3:Contents", ns):
        key = (node.findtext("s3:Key", default="", namespaces=ns) or "").strip()
        if not key:
            continue
        size_raw = node.findtext("s3:Size", default="0", namespaces=ns) or "0"
        modified = node.findtext("s3:LastModified", default="", namespaces=ns) or ""
        try:
            size = int(size_raw)
        except ValueError:
            size = 0
        try:
            last_modified = datetime.fromisoformat(modified.replace("Z", "+00:00"))
        except ValueError:
            last_modified = None
        items.append({"key": key, "size": size, "last_modified": last_modified})
    truncated = (root.findtext("s3:IsTruncated", default="false", namespaces=ns) or "").lower()
    token = root.findtext("s3:NextContinuationToken", default=None, namespaces=ns)
    return items, (token if truncated == "true" else None)


def list_objects(prefix: str = "", *, max_pages: int = 200) -> list[dict[str, Any]]:
    """Список объектов bucket: `[{key, size, last_modified}]`.

    `last_modified` — timezone-aware `datetime` или `None`, если MinIO не отдал дату
    (для «старше 24 часов» такое считается свежим и не удаляется).
    Ошибки сети/прав не бросаются: возвращается пустой список и предупреждение.
    """
    config = _config()
    if config is None:
        logger.warning("MINIO_* не заданы — листинг bucket недоступен")
        return []

    canonical_uri = "/" + _uri_encode(bucket())
    collected: list[dict[str, Any]] = []
    token: str | None = None
    for _page in range(max(1, int(max_pages))):
        params = {"list-type": "2", "max-keys": "1000"}
        if prefix:
            params["prefix"] = prefix
        if token:
            params["continuation-token"] = token
        query = _canonical_query(params)
        url, headers = _sign("GET", canonical_uri, query, EMPTY_SHA256, config=config)
        try:
            with httpx.Client(timeout=30) as client:
                response = client.request("GET", url, headers=headers)
        except httpx.HTTPError as exc:
            logger.warning("MinIO недоступен при листинге: %s", exc)
            return collected
        if response.status_code != 200:
            logger.warning(
                "MinIO отказал в листинге: HTTP %s %s",
                response.status_code,
                (response.text or "")[:200],
            )
            return collected
        page_items, token = _parse_list_response(response.text)
        collected.extend(page_items)
        if not token:
            break
    return collected

