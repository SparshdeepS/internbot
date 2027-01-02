"""HTTP client that respects rate limits, robots.txt, Retry-After and size limits."""

from __future__ import annotations

import asyncio
import random
import time
from collections import defaultdict
from typing import Any
from urllib.parse import urlsplit
from urllib.robotparser import RobotFileParser

import httpx

from internagent.security.urls import assert_safe_url

USER_AGENT = "internagent/0.1 (personal job-search assistant)"
MAX_BYTES = 60 * 1024 * 1024


class FetchError(RuntimeError):
    def __init__(self, message: str, *, status: int | None = None, retryable: bool = False):
        super().__init__(message)
        self.status, self.retryable = status, retryable


class NotFound(FetchError):
    pass


class RobotsDisallowed(FetchError):
    pass


def read_json(resp: httpx.Response) -> Any:
    """Sites under maintenance answer with a web page and status 200."""
    try:
        return resp.json()
    except ValueError as exc:
        raise FetchError(f"{resp.url.host} is not answering properly, probably maintenance", retryable=True) from exc


class PoliteClient:
    def __init__(
        self,
        transport: httpx.AsyncBaseTransport | None = None,
        *,
        max_retries: int = 3,
        respect_robots: bool = True,
        backoff: float = 1.0,
    ):
        self._client = httpx.AsyncClient(transport=transport, timeout=30, headers={"User-Agent": USER_AGENT})
        self._mocked = transport is not None
        self._max_retries, self._respect_robots, self._backoff = max_retries, respect_robots, backoff
        self._next_slot: dict[str, float] = defaultdict(float)
        self._robots: dict[str, RobotFileParser] = {}
        self.etags: dict[str, str] = {}

    async def aclose(self) -> None:
        await self._client.aclose()

    async def _wait_turn(self, host: str, rpm: int) -> None:
        now = time.monotonic()
        slot = max(now, self._next_slot[host])
        self._next_slot[host] = slot + 60 / rpm
        if slot > now:
            await asyncio.sleep(slot - now)

    async def _send(self, method: str, url: str, headers: dict[str, str], body: Any) -> httpx.Response:
        for _ in range(6):  # follow redirects ourselves so every hop is checked
            if not self._mocked:
                await assert_safe_url(url)
            async with self._client.stream(method, url, headers=headers, json=body) as resp:
                if resp.is_redirect and "location" in resp.headers:
                    url = str(resp.url.join(resp.headers["location"]))
                    continue
                chunks, size = [], 0
                async for chunk in resp.aiter_bytes():
                    size += len(chunk)
                    if size > MAX_BYTES:
                        raise FetchError(f"response from {resp.url.host} is too large")
                    chunks.append(chunk)
                done = httpx.Response(resp.status_code, request=resp.request, content=b"".join(chunks))
                done.headers.update(
                    {
                        k: v
                        for k, v in resp.headers.items()
                        if k.lower() not in ("content-encoding", "content-length", "transfer-encoding")
                    }
                )
                return done
        raise FetchError("too many redirects")

    async def request(
        self, method: str, url: str, *, rpm: int = 20, json: Any = None, robots: bool = False, use_etag: bool = False
    ) -> httpx.Response | None:
        """Return the response, or None when `use_etag` is set and nothing changed."""
        if robots and self._respect_robots and not await self._robots_allow(url, rpm):
            raise RobotsDisallowed(f"robots.txt disallows {url}")
        host = urlsplit(url).hostname or ""
        headers = {"If-None-Match": self.etags[url]} if use_etag and url in self.etags else {}
        for attempt in range(self._max_retries + 1):
            await self._wait_turn(host, rpm)
            delay = self._backoff * 2**attempt + random.uniform(0, self._backoff)
            try:
                resp = await self._send(method, url, headers, json)
            except httpx.TransportError as exc:
                if attempt == self._max_retries:
                    raise FetchError(f"{host}: {type(exc).__name__}", retryable=True) from exc
                await asyncio.sleep(delay)
                continue
            if resp.status_code == 304:
                return None
            if resp.status_code in (404, 410):
                raise NotFound(f"{host} returned {resp.status_code}", status=resp.status_code)
            if resp.status_code == 429 or resp.status_code >= 500:
                if attempt == self._max_retries:
                    raise FetchError(f"{host} returned {resp.status_code}", status=resp.status_code, retryable=True)
                after = resp.headers.get("retry-after", "")
                await asyncio.sleep(min(float(after), 300) if after.isdigit() else delay)
                continue
            if resp.status_code >= 400:
                raise FetchError(f"{host} returned {resp.status_code}", status=resp.status_code)
            if use_etag and "etag" in resp.headers:
                self.etags[url] = resp.headers["etag"]
            return resp
        raise AssertionError("unreachable")

    async def get_json(self, url: str, **kw: Any) -> Any:
        resp = await self.request("GET", url, **kw)
        return None if resp is None else read_json(resp)

    async def _robots_allow(self, url: str, rpm: int) -> bool:
        parts = urlsplit(url)
        origin = f"{parts.scheme}://{parts.netloc}"
        if origin not in self._robots:
            parser = RobotFileParser()
            try:
                resp = await self.request("GET", f"{origin}/robots.txt", rpm=rpm)
                parser.parse(resp.text.splitlines() if resp else [])
            except FetchError as exc:
                if exc.status is None or exc.status >= 500 or exc.status == 429:
                    raise
                parser.parse([])  # 4xx: no robots.txt, everything allowed
            self._robots[origin] = parser
        return self._robots[origin].can_fetch(USER_AGENT, url)
