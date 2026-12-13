"""Hiring outlook score (0-6) from three demand-side signals.

| Signal                                         | 0 pts  | 1 pt    | 2 pts            |
|------------------------------------------------|--------|---------|------------------|
| Demand pressure: relevant postings, last 30 d  | < 20   | 20-100  | > 100            |
| Employer competition: distinct employers       | < 10   | 10-40   | > 40             |
| Profile scarcity: senior/lead share, or niche  | < 25%  | 25-50%  | > 50% or niche   |

0-2 Favourable, 3-4 Competitive, 5-6 Hard to fill. Adzuna shows demand,
not candidate supply, so this is a demand-side proxy.
"""
from __future__ import annotations

from typing import Optional

from ..schemas import OutlookScore

NICHE_MARKET_COUNT = 50


def score_outlook(recent_30d: int, n_employers: int, senior_share: float,
                  market_count: Optional[int], n_relevant: int) -> OutlookScore:
    demand = 0 if recent_30d < 20 else 1 if recent_30d <= 100 else 2
    competition = 0 if n_employers < 10 else 1 if n_employers <= 40 else 2
    niche = market_count is not None and market_count < NICHE_MARKET_COUNT
    scarcity = 2 if (senior_share > 0.5 or niche) else 1 if senior_share >= 0.25 else 0
    total = demand + competition + scarcity
    rating = "Favourable" if total <= 2 else "Competitive" if total <= 4 else "Hard to fill"
    if n_relevant == 0:
        rating, total = "Hard to fill", max(total, 5)
    return OutlookScore(
        demand_points=demand, competition_points=competition, scarcity_points=scarcity,
        total=min(total, 6), rating=rating,
        signals={"recent_30d_postings": recent_30d, "distinct_employers": n_employers,
                 "senior_share": round(senior_share, 3), "niche": niche},
    )
