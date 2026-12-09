from __future__ import annotations

import asyncio
import json
import logging
from typing import Any

import httpx

logger = logging.getLogger(__name__)


class FetchError(Exception):
    """Raised when an external HTTP fetch fails after retries or returns non-JSON."""

    def __init__(self, message: str, status_code: int | None = None, url: str = "") -> None:
        super().__init__(message)
        self.status_code = status_code
        self.url = url


class AsyncHttpClient:
    def __init__(
        self,
        max_concurrency: int = 6,
        base_backoff: float = 1.0,
        default_timeout: float = 20.0,
    ) -> None:
        self._semaphore = asyncio.Semaphore(max_concurrency)
        self._base_backoff = base_backoff
        self._default_timeout = default_timeout
        self._client: httpx.AsyncClient | None = None

    async def __aenter__(self) -> AsyncHttpClient:
        self._client = httpx.AsyncClient(
            headers={"User-Agent": "Mozilla/5.0"},
            follow_redirects=True,
            timeout=self._default_timeout,
        )
        return self

    async def __aexit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        if self._client is not None:
            await self._client.aclose()
            self._client = None

    @property
    def client(self) -> httpx.AsyncClient:
        if self._client is None:
            raise RuntimeError("AsyncHttpClient must be used as an async context manager")
        return self._client

    async def get_json(
        self,
        url: str,
        timeout: float | None = None,
        retries: int = 3,
        headers: dict[str, str] | None = None,
    ) -> Any:
        last_err: Exception | None = None
        for attempt in range(1, retries + 1):
            try:
                async with self._semaphore:
                    resp = await self.client.get(
                        url,
                        timeout=timeout or self._default_timeout,
                        headers=headers,
                    )
                if resp.status_code == 200:
                    try:
                        return resp.json()
                    except (json.JSONDecodeError, ValueError) as exc:
                        snippet = resp.text[:160].replace("\n", " ")
                        raise FetchError(
                            f"Non-JSON response from {url}: {snippet}",
                            status_code=200,
                            url=url,
                        ) from exc

                if resp.status_code in (429, 500, 502, 503, 504):
                    last_err = FetchError(
                        f"HTTP {resp.status_code} from {url}",
                        status_code=resp.status_code,
                        url=url,
                    )
                    if attempt < retries:
                        await asyncio.sleep(self._base_backoff * (2 ** (attempt - 1)))
                        continue
                    raise last_err

                raise FetchError(
                    f"HTTP {resp.status_code} from {url}: {resp.text[:160]}",
                    status_code=resp.status_code,
                    url=url,
                )
            except (httpx.TimeoutException, httpx.TransportError) as exc:
                last_err = FetchError(f"Transport error for {url}: {exc}", url=url)
                if attempt < retries:
                    await asyncio.sleep(self._base_backoff * (2 ** (attempt - 1)))
                    continue
                raise last_err from exc

        assert last_err is not None
        raise last_err

    async def post_json(
        self,
        url: str,
        json_body: dict[str, Any],
        headers: dict[str, str] | None = None,
        timeout: float = 30.0,
        retries: int = 3,
    ) -> tuple[int, Any]:
        last_status = 0
        last_payload: Any = ""
        for attempt in range(1, retries + 1):
            try:
                async with self._semaphore:
                    resp = await self.client.post(
                        url,
                        json=json_body,
                        headers=headers,
                        timeout=timeout,
                    )
                last_status = resp.status_code
                try:
                    last_payload = resp.json()
                except (json.JSONDecodeError, ValueError):
                    last_payload = resp.text

                if resp.status_code in (429, 500, 502, 503, 504) and attempt < retries:
                    await asyncio.sleep(self._base_backoff * (2 ** (attempt - 1)))
                    continue
                return resp.status_code, last_payload
            except (httpx.TimeoutException, httpx.TransportError) as exc:
                last_payload = str(exc)
                if attempt < retries:
                    await asyncio.sleep(self._base_backoff * (2 ** (attempt - 1)))
                    continue
                return 0, last_payload
        return last_status, last_payload
