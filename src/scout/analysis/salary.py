"""Compensation statistics: period inference, annualisation, outlier trimming."""
from __future__ import annotations

import math
import re
from typing import Optional

from ..config import HOURS_PER_YEAR, MIN_SALARIES_FOR_BAND
from ..schemas import CompStats, Posting

# Plausible annual ranges per currency; values outside are data errors.
PLAUSIBLE_ANNUAL = {
    "INR": (100_000, 20_000_000), "USD": (15_000, 1_000_000), "GBP": (10_000, 500_000),
    "EUR": (10_000, 500_000), "CAD": (15_000, 800_000), "AUD": (20_000, 800_000),
    "SGD": (15_000, 800_000), "CHF": (20_000, 900_000), "NZD": (20_000, 700_000),
}
# Magnitude bands per currency: below hour_max -> hourly, below month_max -> monthly.
PERIOD_BANDS = {
    "INR": (2_000, 200_000), "USD": (200, 20_000), "GBP": (150, 12_000), "EUR": (150, 12_000),
    "CAD": (200, 20_000), "AUD": (200, 20_000), "SGD": (200, 25_000), "CHF": (200, 25_000),
}
# Static rates to USD (dated; written to assumptions when used).
RATES_TO_USD = {"USD": 1.0, "INR": 0.0118, "GBP": 1.27, "EUR": 1.09, "CAD": 0.73, "AUD": 0.66,
                "SGD": 0.75, "CHF": 1.13, "NZD": 0.60, "ZAR": 0.055, "BRL": 0.18, "MXN": 0.055, "PLN": 0.25}
RATES_DATE = "2026-12-01"

_HOUR = re.compile(r"(per\s*hour|/\s*hr\b|/\s*hour|hourly|an hour|p\.?h\.?\b)", re.I)
_MONTH = re.compile(r"(per\s*month|/\s*month|/\s*mo\b|monthly|p\.?m\.?\b(?!\s*(?:shift|ist|est)))", re.I)
_YEAR = re.compile(r"(per\s*annum|per\s*year|/\s*year|/\s*yr\b|annual|annually|\bp\.?a\.?\b|\bctc\b)", re.I)
_LPA = re.compile(r"(\blpa\b|lakhs?\s*(per\s*annum|p\.?a\.?)?)", re.I)


def infer_period(p: Posting, hint: str, currency: str, value: float) -> tuple[str, bool]:
    """Return (period, was_inferred). Text cues and the LLM hint beat magnitude."""
    text = f"{p.title} {p.description}"
    if _LPA.search(text) and value < 1000:
        return "lpa", False
    if _HOUR.search(text):
        return "hour", False
    if _MONTH.search(text):
        return "month", False
    if _YEAR.search(text):
        return "year", False
    if hint in {"hour", "month", "year"}:
        return hint, False
    hour_max, month_max = PERIOD_BANDS.get(currency, (200, 20_000))
    if value < hour_max:
        return "hour", True
    if value < month_max:
        return "month", True
    return "year", True


def annualise(value: float, period: str) -> float:
    return {"hour": value * HOURS_PER_YEAR, "month": value * 12, "lpa": value * 100_000}.get(period, value)


def percentile(sorted_vals: list[float], q: float) -> float:
    """Linear-interpolation percentile, q in [0, 1]."""
    if not sorted_vals:
        raise ValueError("empty")
    if len(sorted_vals) == 1:
        return sorted_vals[0]
    pos = (len(sorted_vals) - 1) * q
    lo, hi = int(pos), min(int(pos) + 1, len(sorted_vals) - 1)
    return sorted_vals[lo] + (sorted_vals[hi] - sorted_vals[lo]) * (pos - lo)


def convert(value: float, src: str, dst: str, rates: Optional[dict[str, float]] = None) -> Optional[float]:
    rates = rates or RATES_TO_USD
    if src == dst:
        return value
    if src not in rates or dst not in rates:
        return None
    return value * rates[src] / rates[dst]


def compute_comp(postings: list[Posting], hints: dict[str, str], local_currency: str,
                 target_currency: Optional[str] = None,
                 rates: Optional[dict[str, float]] = None) -> CompStats:
    """Disclosed (non-predicted) salaries -> annual median and P25/P75."""
    values: list[tuple[float, str]] = []
    inferred = 0
    predicted = 0
    for p in postings:
        if p.salary_min is None and p.salary_max is None:
            continue
        if p.salary_is_predicted:
            predicted += 1
            continue
        lo = p.salary_min if p.salary_min is not None else p.salary_max
        hi = p.salary_max if p.salary_max is not None else p.salary_min
        if not lo or not hi or lo <= 0:
            continue
        mid = (lo + hi) / 2
        period, was_inferred = infer_period(p, hints.get(p.id, "unknown"), local_currency, mid)
        inferred += was_inferred
        values.append((annualise(mid, period), p.id))

    lo_ok, hi_ok = PLAUSIBLE_ANNUAL.get(local_currency, (1_000, 50_000_000))
    plausible = sorted((v, pid) for v, pid in values if lo_ok <= v <= hi_ok)
    dropped = len(values) - len(plausible)
    if len(plausible) >= 40:  # trim the outer 2.5% only when there is a tail to trim
        k = int(len(plausible) * 0.025)
        if k:
            plausible = plausible[k:-k]
            dropped += 2 * k

    currency = local_currency
    conv_from = None
    if target_currency and target_currency != local_currency and convert(1, local_currency, target_currency, rates):
        plausible = [(convert(v, local_currency, target_currency, rates), pid) for v, pid in plausible]
        currency, conv_from = target_currency, local_currency

    n_rel = max(len(postings), 1)
    stats = CompStats(
        currency=currency, period="year", n_disclosed=len(plausible), n_predicted_excluded=predicted,
        disclosure_share=round(len(values) / n_rel, 3) if postings else 0.0,
        inferred_period_share=round(inferred / len(values), 3) if values else 0.0,
        dropped_outliers=dropped, posting_ids=[pid for _, pid in plausible], converted_from=conv_from,
    )
    if len(plausible) >= MIN_SALARIES_FOR_BAND:
        vals = [v for v, _ in plausible]
        stats.p25, stats.median, stats.p75 = (round(percentile(vals, q), -2) for q in (0.25, 0.5, 0.75))
    return stats


_SYMBOL = {"INR": "₹", "USD": "$", "GBP": "£", "EUR": "€", "AUD": "A$", "CAD": "C$", "SGD": "S$"}


def fmt_money(v: Optional[float], currency: str) -> str:
    """₹12.5L / ₹1.20Cr for INR, $95k for others. Half-up rounding (matches the web UI)."""
    if v is None:
        return "n/a"
    sym = _SYMBOL.get(currency, currency + " ")
    half_up = lambda x: math.floor(x + 0.5)  # noqa: E731
    if currency == "INR":
        if v >= 10_000_000:
            return f"{sym}{half_up(v / 100_000) / 100:.2f}Cr"
        return f"{sym}{half_up(v / 10_000) / 10:.1f}L"
    if v >= 1000:
        return f"{sym}{half_up(v / 1000)}k"
    return f"{sym}{half_up(v)}"
