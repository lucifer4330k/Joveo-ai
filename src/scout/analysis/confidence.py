"""Confidence tags, set by rules, never by the LLM.

Thresholds (also documented in the README):

| Insight type      | High                                      | Medium                       | Low                         |
|-------------------|-------------------------------------------|------------------------------|-----------------------------|
| Demand            | >= 30 relevant postings                   | 10-29                        | < 10                        |
| Top employers     | >= 30 postings and top employer >= 3      | 10-29 postings               | < 10                        |
| Salary range      | >= 20 disclosed and IQR/median <= 0.6     | 8-19 disclosed, or wider     | 5-7, or >30% inferred period|
| Disclosure share  | >= 30 relevant postings                   | 10-29                        | < 10                        |
| Skill frequency   | >= 30 analysed and share >= 20%           | 10-29 analysed or 10-20%     | < 10 analysed or < 10%      |

Modifier: data from a broadened search drops one level.
"""
from __future__ import annotations

from typing import Literal, Optional

Level = Literal["High", "Medium", "Low"]
_ORDER: list[Level] = ["Low", "Medium", "High"]


def _by_count(n: int) -> Level:
    return "High" if n >= 30 else "Medium" if n >= 10 else "Low"


def drop_one(level: Level) -> Level:
    return _ORDER[max(_ORDER.index(level) - 1, 0)]


def demand_conf(n_relevant: int, broadened: bool) -> Level:
    lvl = _by_count(n_relevant)
    return drop_one(lvl) if broadened else lvl


def employer_conf(n_relevant: int, top_count: int, broadened: bool) -> Level:
    lvl = _by_count(n_relevant)
    if lvl == "High" and top_count < 3:
        lvl = "Medium"
    return drop_one(lvl) if broadened else lvl


def salary_conf(n_disclosed: int, p25: Optional[float], median: Optional[float], p75: Optional[float],
                inferred_share: float, broadened: bool) -> Level:
    if n_disclosed < 8 or inferred_share > 0.3 or not median:
        lvl: Level = "Low"
    else:
        spread = (p75 - p25) / median if (p25 is not None and p75 is not None) else 9
        lvl = "High" if n_disclosed >= 20 and spread <= 0.6 else "Medium"
    return drop_one(lvl) if broadened else lvl


def disclosure_conf(n_relevant: int, broadened: bool) -> Level:
    return demand_conf(n_relevant, broadened)


def skill_conf(n_analysed: int, share: float, broadened: bool) -> Level:
    if n_analysed < 10 or share < 0.10:
        lvl: Level = "Low"
    elif n_analysed >= 30 and share >= 0.20:
        lvl = "High"
    else:
        lvl = "Medium"
    return drop_one(lvl) if broadened else lvl
