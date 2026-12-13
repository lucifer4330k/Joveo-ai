"""Nodes 3-4: plan_search and approve_plan (the optional second pause)."""
from __future__ import annotations

import json
from typing import Any

from langgraph.types import interrupt
from pydantic import ValidationError

from .. import offline
from ..config import DEFAULT_MAX_DAYS_OLD, MIN_RELEVANT, TARGET_POSTINGS
from ..knowledge import ADZUNA_COUNTRIES
from ..llm import load_prompt, structured
from ..schemas import QA, SearchPlan
from ..state import ScoutState


def plan_search(state: ScoutState) -> dict[str, Any]:
    req = state["request"]
    fallback = lambda: offline.plan(req, DEFAULT_MAX_DAYS_OLD, TARGET_POSTINGS, MIN_RELEVANT)  # noqa: E731
    country = ADZUNA_COUNTRIES.get(req.country_code or "", ("unknown", ""))[0]
    user = (f"Role: {req.role}\nLocation: {req.location} (scope: {req.location_scope}, country: {country}, code: {req.country_code})\n"
            f"Seniority: {req.seniority or 'any'}\nWork mode: {req.work_mode or 'any'}")
    try:
        plan, model = structured(SearchPlan, load_prompt("plan"), user, fallback)
    except RuntimeError:
        plan, model = fallback(), "offline-heuristic"
    # Guardrails: code owns the parts that must match the request exactly.
    plan.country = req.country_code or plan.country
    if req.location_scope == "country":
        plan.where = ""
    elif not plan.where:
        plan.where = req.location or ""
    if req.role and req.role.lower() not in {v.lower() for v in plan.title_variants}:
        plan.title_variants = ([req.role] + plan.title_variants)[:5]
    plan.target_postings, plan.min_relevant = TARGET_POSTINGS, MIN_RELEVANT
    return {"search_plan": plan, "fetch_attempt": 0, "models_used": [model]}


def _parse_resume(value: Any) -> tuple[str, dict | None]:
    if isinstance(value, str):
        v = value.strip().lower()
        if v in {"", "y", "yes", "ok", "approve", "approved"}:
            return "approve", None
        try:
            return "edit", json.loads(value)
        except json.JSONDecodeError:
            return "invalid", None
    if isinstance(value, dict):
        action = str(value.get("action", "approve")).lower()
        return action, value.get("plan")
    return "invalid", None


def approve_plan(state: ScoutState) -> dict[str, Any]:
    plan = state["search_plan"]
    error = None
    while True:  # each pass is one interrupt; a bad edit re-asks with the error
        answer = interrupt({
            "type": "approve_plan",
            "plan": plan.model_dump(),
            "error": error,
            "message": "Approve the search plan, or edit it, before any API quota is spent.",
        })
        action, edit = _parse_resume(answer)
        if action == "approve":
            return {"qa_log": [QA(question="Approve the search plan?", answer="Approved as proposed")]}
        if action == "edit" and isinstance(edit, dict):
            try:
                new = SearchPlan.model_validate({**plan.model_dump(), **edit})
            except ValidationError as exc:
                error = "; ".join(f"{'.'.join(map(str, e['loc']))}: {e['msg']}" for e in exc.errors())
                continue
            if new.country not in ADZUNA_COUNTRIES:
                error = f"country: '{new.country}' is not an Adzuna country code"
                continue
            changed = {k: v for k, v in new.model_dump().items() if plan.model_dump().get(k) != v}
            return {"search_plan": new,
                    "qa_log": [QA(question="Approve the search plan?", answer=f"Edited: {json.dumps(changed)}")]}
        error = "Reply with {'action': 'approve'} or {'action': 'edit', 'plan': {...}}."
