"""Nodes 1-2: intake (parse + assess) and clarify (the first human pause)."""
from __future__ import annotations

import json
import re
from typing import Any, Optional

from langchain_core.runnables import RunnableConfig
from langgraph.store.base import BaseStore
from langgraph.types import interrupt

from .. import offline
from ..config import MAX_CLARIFY_ROUNDS, llm_is_live
from ..knowledge import (
    ADZUNA_COUNTRIES, DEFAULT_READING, ambiguous_root, is_ambiguous_role, lookup_location,
)
from ..llm import load_prompt, structured
from ..schemas import QA, ClarityAssessment, HiringRequest, UserPrefs
from ..state import ScoutState

PREFS_NS = "users"


def user_id_of(config: RunnableConfig) -> str:
    return (config or {}).get("configurable", {}).get("user_id") or "anonymous"


def load_prefs(store: Optional[BaseStore], user_id: str) -> UserPrefs:
    if store is None:
        return UserPrefs()
    item = store.get((PREFS_NS, user_id), "prefs")
    return UserPrefs.model_validate(item.value) if item else UserPrefs()


def ground_location(req: HiringRequest) -> HiringRequest:
    """Reconcile the LLM's reading with the gazetteer (country code, scope)."""
    r = req.model_copy()
    info = lookup_location(r.location)
    if info["unsupported"]:
        r.country_code = None
    elif info["country"]:
        r.country_code = r.country_code or info["country"]
        if r.location_scope == "unknown":
            r.location_scope = info["scope"]
    if r.country_code and r.country_code not in ADZUNA_COUNTRIES:
        r.country_code = None
    if r.currency:
        r.currency = r.currency.upper()[:3]
    return r


def resolve_defaults(req: HiringRequest, prefs: UserPrefs, raw: str, qa_log: list[QA]) -> tuple[HiringRequest, list[str]]:
    """After the clarification cap: pick the most common reading and say so."""
    r, notes = req.model_copy(), []
    if not r.role:
        r.role = re.sub(r"[^A-Za-z ]", " ", raw).strip().title() or "General"
        notes.append(f"No clear role after {MAX_CLARIFY_ROUNDS} rounds; searched for '{r.role}' as typed.")
    elif is_ambiguous_role(r.role):
        root = ambiguous_root(r.role)
        new = DEFAULT_READING.get(root, r.role)
        notes.append(f"'{r.role}' was still ambiguous after {MAX_CLARIFY_ROUNDS} rounds; assumed {new}, the most common reading.")
        r.role = new
    info = lookup_location(r.location)
    if not r.location:
        cc = prefs.country or "us"
        r.location, r.location_scope, r.country_code = ADZUNA_COUNTRIES[cc][0], "country", cc
        notes.append(f"No location given; searched the whole of {r.location}.")
    elif info["unsupported"] or not r.country_code:
        notes.append(f"'{r.location}' is not covered by the Adzuna jobs API; no postings can be fetched for it.")
    elif r.location_scope == "state" and not offline._answered(qa_log, r.location.lower(), "whole of", "specific city"):
        notes.append(f"'{r.location}' taken as the whole state, not a single city.")
    return r, notes


def intake(state: ScoutState, config: RunnableConfig, *, store: Optional[BaseStore] = None) -> dict[str, Any]:
    updates: dict[str, Any] = {}
    assumptions: list[str] = []
    models: list[str] = []
    prefs = state.get("user_prefs") or load_prefs(store, user_id_of(config))
    updates["user_prefs"] = prefs
    raw = state.get("raw_request", "")
    rounds = state.get("clarify_rounds", 0)
    qa_log = state.get("qa_log", [])

    req = state.get("request")
    if req is None:
        req, model = structured(HiringRequest, load_prompt("intake"), f"Hiring request: {raw}",
                                lambda: offline.parse_request(raw))
        models.append(model)
        req = ground_location(req)
        if not req.currency and prefs.currency:
            req.currency = prefs.currency
            assumptions.append(f"Applied your remembered preference: pay shown in {prefs.currency}.")

    # Rule checks first: deterministic, testable, and they cover the brief's named cases.
    ambiguities, questions = offline.rule_questions(req, qa_log)
    if not questions and llm_is_live() and rounds < MAX_CLARIFY_ROUNDS:
        payload = json.dumps({"request": req.model_dump(), "qa_so_far": [q.model_dump() for q in qa_log]}, indent=1)
        try:
            llm_view, model = structured(ClarityAssessment, load_prompt("clarity"), payload,
                                         lambda: ClarityAssessment(is_clear=True))
            models.append(model)
            if not llm_view.is_clear and llm_view.questions:
                ambiguities, questions = llm_view.ambiguities, llm_view.questions[:3]
        except RuntimeError as exc:
            updates.setdefault("warnings", []).append(f"Ambiguity check by LLM failed ({exc.__class__.__name__}); used the rule checks only.")

    clarity = ClarityAssessment(is_clear=not questions, ambiguities=ambiguities, questions=questions[:3])
    if not clarity.is_clear and rounds >= MAX_CLARIFY_ROUNDS:
        req, notes = resolve_defaults(req, prefs, raw, qa_log)
        assumptions += notes
    updates.update(request=req, clarity=clarity, assumptions=assumptions, models_used=models)
    return updates


def _normalise_answers(resume: Any, questions: list[str]) -> list[str]:
    if isinstance(resume, dict):
        resume = resume.get("answers", resume.get("answer", ""))
    if isinstance(resume, str):
        parts = [p.strip() for p in re.split(r"\n|;", resume) if p.strip()]
        resume = parts if len(parts) == len(questions) else [resume.strip()] * len(questions)
    answers = [str(a).strip() for a in (resume or [])]
    return (answers + [""] * len(questions))[: len(questions)]


def clarify(state: ScoutState) -> dict[str, Any]:
    # Questions were generated in intake: this node re-runs from its first line
    # on resume, so it must do nothing non-deterministic before interrupt().
    clarity = state["clarity"]
    rounds = state.get("clarify_rounds", 0)
    resume = interrupt({
        "type": "clarify",
        "round": rounds + 1,
        "max_rounds": MAX_CLARIFY_ROUNDS,
        "questions": clarity.questions,
        "ambiguities": clarity.ambiguities,
        "request": state["request"].model_dump(),
    })
    answers = _normalise_answers(resume, clarity.questions)
    qa = [QA(question=q, answer=a or "(no answer)") for q, a in zip(clarity.questions, answers)]
    req = state["request"]
    payload = json.dumps({"request": req.model_dump(), "answers": [x.model_dump() for x in qa]}, indent=1)
    try:
        updated, model = structured(HiringRequest, load_prompt("merge_answers"), payload,
                                    lambda: offline.merge_answers(req, qa))
    except RuntimeError:
        updated, model = offline.merge_answers(req, qa), "offline-heuristic"
    updated = ground_location(updated)
    return {"request": updated, "qa_log": qa, "clarify_rounds": rounds + 1, "models_used": [model]}
