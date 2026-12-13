"""The jobs API: an Adzuna client (cache, rate limit, retries) and the
`search_jobs` LangChain tool bound to the model in the `gather` node.

The tool returns a one-line summary to the model and the full postings as an
artifact, so the model's context stays small while state keeps every field.
"""
from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import threading
import time
from typing import Optional

import httpx
from langchain_core.tools import tool
from tenacity import (
    RetryError, retry, retry_if_exception, stop_after_attempt, wait_exponential_jitter,
)

from ..config import DATA_DIR, RESULTS_PER_PAGE, jobs_are_live
from ..knowledge import ADZUNA_COUNTRIES
from . import demo_market

BASE_URL = "https://api.adzuna.com/v1/api/jobs/{country}/search/{page}"
CACHE_TTL_S = 24 * 3600


class RateLimiter:
    """Token bucket: `rate` calls per `per` seconds, shared across threads."""

    def __init__(self, rate: int = 20, per: float = 60.0):
        self.capacity, self.per = rate, per
        self.tokens = float(rate)
        self.updated = time.monotonic()
        self.lock = threading.Lock()

    def acquire(self, timeout: float = 30.0) -> bool:
        deadline = time.monotonic() + timeout
        while True:
            with self.lock:
                now = time.monotonic()
                self.tokens = min(self.capacity, self.tokens + (now - self.updated) * self.capacity / self.per)
                self.updated = now
                if self.tokens >= 1:
                    self.tokens -= 1
                    return True
                wait = (1 - self.tokens) * self.per / self.capacity
            if time.monotonic() + wait > deadline:
                return False
            time.sleep(min(wait, 1.0))


class QueryCache:
    """SQLite cache keyed on the full query; saves quota and makes runs reproducible."""

    def __init__(self, path=DATA_DIR / "adzuna_cache.sqlite"):
        self.conn = sqlite3.connect(str(path), check_same_thread=False)
        self.conn.execute("CREATE TABLE IF NOT EXISTS cache (k TEXT PRIMARY KEY, ts REAL, body TEXT)")
        self.lock = threading.Lock()

    @staticmethod
    def key(params: dict) -> str:
        return hashlib.sha256(json.dumps(params, sort_keys=True).encode()).hexdigest()

    def get(self, params: dict) -> Optional[dict]:
        with self.lock:
            row = self.conn.execute("SELECT ts, body FROM cache WHERE k=?", (self.key(params),)).fetchone()
        if row and time.time() - row[0] < CACHE_TTL_S:
            return json.loads(row[1])
        return None

    def put(self, params: dict, body: dict) -> None:
        with self.lock:
            self.conn.execute("REPLACE INTO cache VALUES (?,?,?)", (self.key(params), time.time(), json.dumps(body)))
            self.conn.commit()


class AdzunaError(Exception):
    def __init__(self, message: str, status: int | None = None, retry_after: float | None = None):
        super().__init__(message)
        self.status, self.retry_after = status, retry_after


def _retryable(exc: BaseException) -> bool:
    if isinstance(exc, (httpx.TimeoutException, httpx.TransportError)):
        return True
    return isinstance(exc, AdzunaError) and (exc.status == 429 or (exc.status or 0) >= 500)


class AdzunaClient:
    def __init__(self, app_id: str | None = None, app_key: str | None = None, timeout: float = 10.0):
        self.app_id = app_id or os.getenv("ADZUNA_APP_ID", "")
        self.app_key = app_key or os.getenv("ADZUNA_APP_KEY", "")
        self.http = httpx.Client(timeout=timeout)
        self.limiter = RateLimiter(int(os.getenv("ADZUNA_RATE_PER_MIN", "20")))
        self.cache = QueryCache()

    @retry(retry=retry_if_exception(_retryable), stop=stop_after_attempt(3),
           wait=wait_exponential_jitter(initial=1, max=8), reraise=True)
    def _get(self, url: str, params: dict) -> dict:
        if not self.limiter.acquire():
            raise AdzunaError("local rate limit: try fewer pages", status=429)
        resp = self.http.get(url, params=params, headers={"Accept": "application/json"})
        if resp.status_code == 429 or resp.status_code >= 500:
            ra = resp.headers.get("Retry-After")
            if ra and ra.isdigit():
                time.sleep(min(int(ra), 10))
            raise AdzunaError(f"HTTP {resp.status_code}", status=resp.status_code)
        if resp.status_code >= 400:  # body can echo the request; never pass it on
            raise AdzunaError(f"HTTP {resp.status_code}", status=resp.status_code)
        return resp.json()

    def search(self, what: str, where: str, country: str, page: int = 1, max_days_old: int = 30,
               distance_km: int | None = None, what_exclude: str | None = None) -> tuple[dict, bool]:
        """Return (response body, served_from_cache)."""
        params = {"what": what, "where": where or None, "max_days_old": max_days_old,
                  "results_per_page": RESULTS_PER_PAGE, "sort_by": "date", "distance": distance_km,
                  "what_exclude": what_exclude or None, "content-type": "application/json"}
        params = {k: v for k, v in params.items() if v not in (None, "")}
        cache_key = {"country": country, "page": page, **params}
        cached = self.cache.get(cache_key)
        if cached is not None:
            return cached, True
        body = self._get(BASE_URL.format(country=country, page=page),
                         {"app_id": self.app_id, "app_key": self.app_key, **params})
        self.cache.put(cache_key, body)
        return body, False


_client: AdzunaClient | None = None
_client_lock = threading.Lock()


def get_client() -> AdzunaClient:
    global _client
    with _client_lock:  # one client = one shared rate limiter across parallel runs
        if _client is None:
            _client = AdzunaClient()
        return _client


def _redact(text: str) -> str:
    """Strip Adzuna credentials from any error text before it reaches the model, UI or logs."""
    for secret in (os.getenv("ADZUNA_APP_KEY"), os.getenv("ADZUNA_APP_ID")):
        if secret:
            text = text.replace(secret, "***")
    return text


def _clamp(value, lo: int, hi: int, default: int) -> int:
    try:
        return max(lo, min(hi, int(value)))
    except (TypeError, ValueError):
        return default


def run_search(what: str, where: str, country: str, page: int = 1, max_days_old: int = 30,
               distance_km: int | None = None, what_exclude: str | None = None) -> tuple[dict, str, Optional[str]]:
    """Call the live API (or the demo market). Returns (body, status, error)."""
    # Arguments come from the model: bound them before they reach a URL.
    country = str(country or "").lower()[:2]
    what, where = str(what or "")[:100], str(where or "")[:100]
    what_exclude = str(what_exclude)[:100] if what_exclude else None
    page = _clamp(page, 1, 10, 1)
    max_days_old = _clamp(max_days_old, 1, 365, 30)
    distance_km = _clamp(distance_km, 1, 500, 50) if distance_km is not None else None
    if country not in ADZUNA_COUNTRIES:
        return {"count": 0, "results": []}, "error", f"unsupported country '{country}'"
    if not jobs_are_live():
        return demo_market.search(what, where, country, page, max_days_old, what_exclude), "ok", None
    try:
        body, cached = get_client().search(what, where, country, page, max_days_old, distance_km, what_exclude)
        return body, ("cached" if cached else "ok"), None
    except (AdzunaError, httpx.HTTPError, RetryError, ValueError) as exc:
        return {"count": 0, "results": []}, "error", _redact(str(exc)) or exc.__class__.__name__


@tool(response_format="content_and_artifact")
def search_jobs(what: str, where: str, country: str, page: int = 1, max_days_old: int = 30,
                distance_km: Optional[int] = None, what_exclude: Optional[str] = None) -> tuple[str, dict]:
    """Search live job postings on Adzuna. One page returns up to 50 postings, newest first.

    Args:
        what: Job title keywords, e.g. "Data Analyst".
        where: City, state or region. Use "" to search the whole country.
        country: Two-letter Adzuna country code, lowercase (in, us, gb, ...).
        page: Result page, starting at 1. Only fetch page 2+ if the previous page was full.
        max_days_old: Only postings created within this many days.
        distance_km: Optional radius around `where` in km.
        what_exclude: Optional space-separated words to exclude from titles.
    """
    t0 = time.monotonic()
    body, status, error = run_search(what, where, country, page, max_days_old, distance_km, what_exclude)
    latency = int((time.monotonic() - t0) * 1000)
    results = body.get("results", []) or []
    count = body.get("count")
    event = {"query": what, "where": where, "country": country, "page": page, "results": len(results),
             "total": count, "status": status, "latency_ms": latency, "error": error}
    if error:
        content = f"ERROR: {error}. Try fewer pages or a different query."
    else:
        content = f"{len(results)} results (total {count}) for '{what}' in {where or country.upper()} (page {page})"
    return content, {"event": event, "count": count, "results": results}
