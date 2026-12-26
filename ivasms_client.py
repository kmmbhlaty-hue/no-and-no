import asyncio
import logging
import time
from collections import deque
from typing import Any

import aiohttp

logger = logging.getLogger(__name__)


class IvasmsApiError(Exception):
    def __init__(self, status: int, code: str, message: str, retry_after: int | None = None):
        self.status = status
        self.code = code
        self.message = message
        self.retry_after = retry_after
        super().__init__(f"[{status}] {code}: {message}")


class IvasmsClient:
    """Async client for iVASMS v1 API with built-in 10 req/min rate limiting."""

    def __init__(self, api_key: str, base_url: str = "https://www.ivasms.com/api/v1"):
        self.api_key = api_key
        self.base_url = base_url.rstrip("/")
        self._session: aiohttp.ClientSession | None = None
        self._lock = asyncio.Lock()
        # Keep timestamps of requests in the last 60s (max 10 req/min per iVASMS docs)
        self._req_times: deque[float] = deque()
        self._max_per_minute = 9  # Leave 1 request safety margin

    async def _get_session(self) -> aiohttp.ClientSession:
        if self._session is None or self._session.closed:
            self._session = aiohttp.ClientSession(
                headers={
                    "Authorization": f"Bearer {self.api_key}",
                    "Accept": "application/json",
                },
                timeout=aiohttp.ClientTimeout(total=25),
            )
        return self._session

    async def close(self) -> None:
        if self._session and not self._session.closed:
            await self._session.close()

    async def _wait_for_rate_limit(self) -> None:
        async with self._lock:
            now = time.monotonic()
            while self._req_times and now - self._req_times[0] >= 60.0:
                self._req_times.popleft()

            if len(self._req_times) >= self._max_per_minute:
                sleep_for = 60.5 - (now - self._req_times[0])
                if sleep_for > 0:
                    logger.debug("Rate limit guard sleeping %.1fs", sleep_for)
                    await asyncio.sleep(sleep_for)
                now = time.monotonic()
                while self._req_times and now - self._req_times[0] >= 60.0:
                    self._req_times.popleft()

            self._req_times.append(time.monotonic())

    async def _request(self, path: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        url = f"{self.base_url}/{path.lstrip('/')}"
        clean_params = {k: v for k, v in (params or {}).items() if v is not None}

        for attempt in range(2):
            await self._wait_for_rate_limit()
            session = await self._get_session()
            async with session.get(url, params=clean_params) as resp:
                try:
                    data = await resp.json(content_type=None)
                except Exception:
                    text = await resp.text()
                    raise IvasmsApiError(resp.status, "INVALID_RESPONSE", text[:200])

                if resp.status == 429:
                    err = data.get("error", {}) if isinstance(data, dict) else {}
                    retry_after = int(err.get("retry_after") or resp.headers.get("Retry-After") or 60)
                    if attempt == 0 and retry_after <= 65:
                        logger.warning("429 RATE_LIMIT_EXCEEDED, retrying after %ds", retry_after)
                        await asyncio.sleep(retry_after + 1)
                        continue
                    raise IvasmsApiError(
                        429,
                        err.get("code", "RATE_LIMIT_EXCEEDED"),
                        err.get("message", "Rate limit exceeded"),
                        retry_after=retry_after,
                    )

                if resp.status >= 400 or not data.get("success", False):
                    err = data.get("error", {}) if isinstance(data, dict) else {}
                    raise IvasmsApiError(
                        resp.status,
                        err.get("code", "API_ERROR"),
                        err.get("message", str(data)),
                    )

                return data

        raise IvasmsApiError(429, "RATE_LIMIT_EXCEEDED", "Rate limit exceeded after retry")

    async def get_numbers(
        self,
        range_name: str | None = None,
        per_page: int = 100,
        page: int = 1,
    ) -> dict[str, Any]:
        return await self._request(
            "/numbers",
            {"range_name": range_name, "per_page": per_page, "page": page},
        )

    async def get_all_numbers(self, max_pages: int = 20) -> list[dict[str, Any]]:
        all_items: list[dict[str, Any]] = []
        page = 1
        while page <= max_pages:
            res = await self.get_numbers(per_page=100, page=page)
            items = res.get("data", [])
            all_items.extend(items)
            pagination = res.get("pagination", {})
            last_page = int(pagination.get("last_page", 1))
            if page >= last_page or not items:
                break
            page += 1
        return all_items

    async def get_messages(
        self,
        number: str | None = None,
        start_date: str | None = None,
        end_date: str | None = None,
        per_page: int = 200,
    ) -> dict[str, Any]:
        return await self._request(
            "/messages",
            {
                "number": number,
                "start_date": start_date,
                "end_date": end_date,
                "per_page": per_page,
            },
        )

    async def get_statistics(
        self,
        start_date: str | None = None,
        end_date: str | None = None,
        group_by: str = "day",
    ) -> dict[str, Any]:
        return await self._request(
            "/statistics",
            {"start_date": start_date, "end_date": end_date, "group_by": group_by},
        )
