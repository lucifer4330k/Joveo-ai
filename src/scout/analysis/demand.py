"""Demand statistics: recency buckets and top employers."""
from __future__ import annotations

from collections import Counter, defaultdict
from datetime import datetime, timezone
from typing import Optional

from ..schemas import EmployerCount, Posting
from .dedupe import display_company, norm_company

AGENCY_WORDS = ("staffing", "consult", "recruit", "manpower", "placement", "talent solutions", "hr services", "search partners")


def _age_days(p: Posting, now: datetime) -> Optional[int]:
    if not p.created:
        return None
    created = p.created if p.created.tzinfo else p.created.replace(tzinfo=timezone.utc)
    return max((now - created).days, 0)


def recency_buckets(postings: list[Posting], now: Optional[datetime] = None) -> dict[str, int]:
    now = now or datetime.now(timezone.utc)
    buckets = {"0-7 days": 0, "8-30 days": 0, "31+ days": 0, "unknown": 0}
    for p in postings:
        age = _age_days(p, now)
        if age is None:
            buckets["unknown"] += 1
        elif age <= 7:
            buckets["0-7 days"] += 1
        elif age <= 30:
            buckets["8-30 days"] += 1
        else:
            buckets["31+ days"] += 1
    if not buckets["unknown"]:
        buckets.pop("unknown")
    return buckets


def top_employers(postings: list[Posting], k: int = 10) -> tuple[list[EmployerCount], int]:
    """Top k employers after name normalisation, plus the distinct-employer count."""
    ids: dict[str, list[str]] = defaultdict(list)
    names: dict[str, Counter] = defaultdict(Counter)
    for p in postings:
        key = norm_company(p.company)
        if key == "unknown":
            continue
        ids[key].append(p.id)
        names[key][display_company(p.company)] += 1
    ranked = sorted(ids.items(), key=lambda kv: (-len(kv[1]), kv[0]))
    out = []
    for key, pids in ranked[:k]:
        display = names[key].most_common(1)[0][0]
        out.append(EmployerCount(name=display, count=len(pids), posting_ids=pids[:10],
                                 is_agency=any(w in key for w in AGENCY_WORDS)))
    return out, len(ids)
