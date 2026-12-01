"""HTTP plumbing: per-venue token bucket and exponential backoff on 429/5xx."""

from __future__ import annotations

import asyncio
import logging
import random
import time
from collections import Counter

import httpx

log = logging.getLogger(__name__)


class TokenBucket:
    def __init__(self, rate_per_s: float, burst: int | None = None):
        self.rate = rate_per_s
        self.capacity = burst or max(1, int(rate_per_s))
        self.tokens = float(self.capacity)
        self.updated = time.monotonic()
        self._lock = asyncio.Lock()

    async def acquire(self, n: float = 1.0) -> None:
        async with self._lock:
            while True:
                now = time.monotonic()
                self.tokens = min(self.capacity, self.tokens + (now - self.updated) * self.rate)
                self.updated = now
                if self.tokens >= n:
                    self.tokens -= n
                    return
                await asyncio.sleep((n - self.tokens) / self.rate)


class VenueHTTP:
    """Thin async client. Never logs headers (they can carry auth)."""

    def __init__(
        self,
        base_url: str,
        rate_per_s: float,
        burst: int | None = None,
        max_retries: int = 4,
        timeout: float = 10.0,
        transport: httpx.AsyncBaseTransport | None = None,
    ):
        self.base_url = base_url.rstrip("/")
        self.bucket = TokenBucket(rate_per_s, burst)
        self.max_retries = max_retries
        self.client = httpx.AsyncClient(
            base_url=self.base_url, timeout=timeout, transport=transport
        )
        self.stats: Counter[str] = Counter()  # requests, status codes, retries

    async def request(self, method: str, path: str, **kw) -> httpx.Response:
        attempt = 0
        while True:
            await self.bucket.acquire()
            self.stats["requests"] += 1
            try:
                resp = await self.client.request(method, path, **kw)
            except httpx.TransportError as e:
                self.stats["transport_error"] += 1
                if attempt >= self.max_retries:
                    raise
                log.warning("transport error on %s %s: %s", method, path, type(e).__name__)
            else:
                self.stats[str(resp.status_code)] += 1
                if resp.status_code != 429 and resp.status_code < 500:
                    return resp
                if attempt >= self.max_retries:
                    resp.raise_for_status()
                log.warning("%s on %s %s, backing off", resp.status_code, method, path)
                retry_after = resp.headers.get("retry-after")
                if retry_after and retry_after.isdigit():
                    await asyncio.sleep(min(float(retry_after), 30.0))
                    attempt += 1
                    continue
            await asyncio.sleep(min(30.0, 0.5 * 2**attempt) * (0.5 + random.random()))
            attempt += 1

    async def get_json(self, path: str, **kw):
        resp = await self.request("GET", path, **kw)
        resp.raise_for_status()
        return resp.json()

    async def aclose(self) -> None:
        await self.client.aclose()
