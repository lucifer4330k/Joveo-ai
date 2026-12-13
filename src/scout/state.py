"""ScoutState: the one typed state every node reads and writes.

Reducers are used only where several nodes, retries or parallel Send branches
append to the same field; everything else is a plain overwrite.
"""
from __future__ import annotations

import operator
from typing import Annotated, Optional, TypedDict

from langchain_core.messages import AnyMessage
from langgraph.graph.message import add_messages

from .schemas import (
    QA, BatchExtraction, ClarityAssessment, FetchEvent, HiringRequest, MarketBrief,
    MarketStats, Posting, SearchPlan, UserPrefs,
)


def merge_postings(old: dict[str, Posting] | None, new: dict[str, Posting] | None) -> dict[str, Posting]:
    """Union keyed by Adzuna id: re-fetching a posting on a retry is a no-op."""
    merged = dict(old or {})
    for pid, posting in (new or {}).items():
        merged.setdefault(pid, posting)
    return merged


def max_or_none(old: Optional[int], new: Optional[int]) -> Optional[int]:
    """Keep the largest Adzuna market count seen across attempts."""
    if old is None:
        return new
    if new is None:
        return old
    return max(old, new)


class ScoutState(TypedDict, total=False):
    # --- input -----------------------------------------------------------
    raw_request: str
    auto_approve: bool

    # --- intake & clarification -----------------------------------------
    request: HiringRequest
    clarity: ClarityAssessment
    clarify_rounds: int
    qa_log: Annotated[list[QA], operator.add]
    assumptions: Annotated[list[str], operator.add]
    user_prefs: UserPrefs

    # --- search ------------------------------------------------------------
    search_plan: SearchPlan
    fetch_attempt: int
    messages: Annotated[list[AnyMessage], add_messages]
    postings: Annotated[dict[str, Posting], merge_postings]
    n_fetched: int
    relevant_ids: list[str]
    dedupe_removed: int
    market_count: Annotated[Optional[int], max_or_none]
    fetch_log: Annotated[list[FetchEvent], operator.add]

    # --- analysis ----------------------------------------------------------
    batch_results: Annotated[list[BatchExtraction], operator.add]
    stats: MarketStats

    # --- brief ---------------------------------------------------------------
    brief: MarketBrief
    brief_errors: list[str]
    brief_attempts: int
    brief_markdown: str
    warnings: Annotated[list[str], operator.add]
    models_used: Annotated[list[str], operator.add]


class BatchInput(TypedDict):
    """Private input of one parallel analyse_batch branch (sent via Send)."""

    batch_id: int
    target_role: str
    postings: list[dict]
