"""Live currency rates from Frankfurter (free, no key; European Central Bank reference rates).

Used only when a brief converts pay into another currency. Any failure falls back
to the dated static table in analysis/salary.py, and the brief says which was used.
"""
from __future__ import annotations

import logging
import threading
import time

import httpx

from ..analysis.salary import RATES_DATE, RATES_TO_USD
from ..config import _flag

log = logging.getLogger(__name__)

FX_URL = "https://api.frankfurter.dev/v1/latest"
CACHE_SECONDS = 12 * 3600  # ECB publishes once per working day
RETRY_AFTER_FAILURE = 600  # while the service is down, don't make every run wait on it
MAX_DRIFT = 3.0            # a live rate more than 3x away from the static one is treated as bad data

_lock = threading.Lock()
_cache: tuple[float, dict[str, float], str] | None = None  # (fetched_at, rates_to_usd, date)
_failed_at = 0.0


def _fetch() -> tuple[dict[str, float], str]:
    resp = httpx.get(FX_URL, params={"base": "USD", "symbols": ",".join(c for c in RATES_TO_USD if c != "USD")},
                     timeout=5.0)
    resp.raise_for_status()
    body = resp.json()
    if not isinstance(body, dict) or not isinstance(body.get("rates"), dict):
        raise ValueError("unexpected FX response shape")
    rates = {"USD": 1.0}
    for cur, per_usd in body["rates"].items():
        # Trust boundary: keep only known currencies whose rate is a positive number near the static one.
        if cur not in RATES_TO_USD or isinstance(per_usd, bool) or not isinstance(per_usd, (int, float)) or per_usd <= 0:
            continue
        to_usd = 1.0 / per_usd
        if 1 / MAX_DRIFT <= to_usd / RATES_TO_USD[cur] <= MAX_DRIFT:
            rates[cur] = to_usd
    return rates, str(body.get("date", ""))[:10]


def get_rates() -> tuple[dict[str, float], str, str]:
    """Return (rates to USD, rates date, source label). Never raises."""
    global _cache, _failed_at
    static = (RATES_TO_USD, RATES_DATE, "static reference rates")
    if _flag("SCOUT_OFFLINE"):
        return static
    with _lock:
        now = time.time()
        if _cache and now - _cache[0] < CACHE_SECONDS:
            return _cache[1], _cache[2], "live ECB rates (Frankfurter)"
        if now - _failed_at < RETRY_AFTER_FAILURE:
            return static
        try:
            rates, date = _fetch()
        except Exception:  # any failure here must degrade to static rates, never fail the run
            _failed_at = now
            log.warning("live FX rates unavailable; using static rates", exc_info=True)
            return static
        # A currency missing from the live feed keeps its static rate.
        _cache = (time.time(), {**RATES_TO_USD, **rates}, date)
        return _cache[1], date, "live ECB rates (Frankfurter)"
