"""HTTP-клиент расписания МАИ с вежливой паузой, backoff при 403 и CA Минцифры."""
from __future__ import annotations

import random
import time
import urllib.parse

import httpx
from bs4 import BeautifulSoup

from ... import tls_ca
from ...logging_setup import get_logger
from ...settings import Settings
from ...ssrf import install_ssrf_pinning
from .models import BRANCH_MARKERS, DETAIL_URL, GROUPS_URL, SESSION_URL, squash

logger = get_logger("mai_schedule_structure")

#: Сколько ждать после 403 от nginx МАИ (лимит ~2 запроса/с на IP).
BLOCK_SLEEP_BASE = 60.0
#: Максимум повторов на 403 (потом прогон останавливается, данные уже сохранены).
BLOCK_RETRIES = 2
#: Последовательность пауз для многочасового обхода (`--group-first`): 60/120/180/300 с.
GROUP_FIRST_BACKOFF = (60.0, 120.0, 180.0, 300.0)
#: Сколько раз пройти последовательность целиком, прежде чем сдаться.
GROUP_FIRST_BLOCK_ROUNDS = 3


class ScheduleBlocked(RuntimeError):
    """МАИ ответил 403 даже после пауз: прогон нужно остановить, не портя данные."""


class ScheduleClient:
    """HTTP-клиент расписания МАИ с вежливой паузой и объединённым CA-бандлом."""

    def __init__(
        self,
        settings: Settings,
        delay: tuple[float, float] = (0.6, 1.0),
        *,
        block_backoff: tuple[float, ...] | None = None,
        block_rounds: int = 1,
    ):
        self._delay = delay
        self._block_backoff = tuple(
            block_backoff
            or tuple(BLOCK_SLEEP_BASE * (index + 1) for index in range(BLOCK_RETRIES + 1))
        )
        self._block_rounds = max(1, int(block_rounds))
        self.block_waits = 0
        self.requests = 0
        self._client = install_ssrf_pinning(
            httpx.Client(
                verify=tls_ca.verify_value(True),
                timeout=max(60.0, float(settings.http_timeout)),
                follow_redirects=True,
                headers={
                    "User-Agent": settings.user_agent,
                    "Accept": "text/html,application/xhtml+xml,*/*;q=0.8",
                    "Accept-Language": "ru,en;q=0.8",
                },
            )
        )

    def close(self) -> None:
        self._client.close()

    def __enter__(self) -> "ScheduleClient":
        return self

    def __exit__(self, *_exc) -> None:
        self.close()

    def _get(self, url: str, params: dict | None = None) -> httpx.Response:
        """GET с паузой; 403 (nginx-лимит МАИ) → пауза и повтор, потом ScheduleBlocked."""
        max_attempts = len(self._block_backoff) * self._block_rounds + 1
        for attempt in range(max_attempts):
            time.sleep(random.uniform(*self._delay))
            response = self._client.get(url, params=params)
            self.requests += 1
            if response.status_code != 403:
                return response
            self.block_waits += 1
            wait = self._block_backoff[min(attempt, len(self._block_backoff) - 1)]
            logger.warning(
                "403 от МАИ (ожидание %d/%d, пауза %.0f c) — повтор запроса",
                self.block_waits,
                max_attempts - 1,
                wait,
            )
            if attempt == max_attempts - 1:
                break
            time.sleep(wait)
        raise ScheduleBlocked(url)

    def departments(self) -> list[tuple[str, int | None]]:
        """Опции фильтра «Институт»: (value для запроса, номер института)."""
        soup = BeautifulSoup(self._get(GROUPS_URL + "?").text, "lxml")
        result: list[tuple[str, int | None]] = []
        for option in soup.select("#department option"):
            value = squash(option.get("value"))
            if not value or "№" not in value:
                continue
            if any(marker in value for marker in BRANCH_MARKERS):
                result.append((value, None))
                continue
            import re

            found = re.search(r"№\s*(\d+)", value)
            result.append((value, int(found.group(1)) if found else None))
        return result

    def group_codes(self, department: str) -> list[str]:
        """Шифры групп департамента (`a[href*="index.php?group="]`)."""
        response = self._get(GROUPS_URL, params={"department": department, "course": "all"})
        soup = BeautifulSoup(response.text, "lxml")
        codes: list[str] = []
        for anchor in soup.select('a[href*="index.php?group="]'):
            href = anchor.get("href") or ""
            if "group=" not in href:
                continue
            tail = href.split("group=", 1)[1]
            code = squash(urllib.parse.unquote(tail.split("&", 1)[0]))
            if code:
                codes.append(code)
        return list(dict.fromkeys(codes))

    def warm(self, code: str) -> None:
        """Прогрев composite-кэша Bitrix: без него недельные URL отдают пусто."""
        self._get(DETAIL_URL + urllib.parse.quote(code) + "&semester=all")

    def week(self, code: str, week: int) -> str:
        return self._get(DETAIL_URL + urllib.parse.quote(code) + f"&week={week}").text

    def session_page(self, code: str) -> str:
        """HTML страницы сессии группы (`session/index.php?group=…`)."""
        return self._get(SESSION_URL + urllib.parse.quote(code)).text
