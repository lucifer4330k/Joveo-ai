"""Nodes 5-8: gather (LLM decides tool calls), tools, collect, broaden."""
from __future__ import annotations

from datetime import datetime
from typing import Any

from langchain_core.messages import AIMessage, HumanMessage, RemoveMessage, SystemMessage, ToolMessage
from langgraph.graph.message import REMOVE_ALL_MESSAGES
from langgraph.prebuilt import ToolNode

from ..analysis.dedupe import dedupe, is_relevant
from ..config import MAX_FETCH_RETRIES, TOOL_CALL_BUDGET
from ..knowledge import ADZUNA_COUNTRIES, SENIORITY_WORDS, widen_location
from ..llm import OFFLINE, load_prompt, tool_model
from ..offline import ScriptedToolCaller
from ..schemas import FetchEvent, Posting
from ..state import ScoutState
from ..tools.adzuna import search_jobs

_tool_node = ToolNode([search_jobs], handle_tool_errors=True)


def tool_calls_used(messages: list) -> int:
    return sum(len(m.tool_calls) for m in messages if isinstance(m, AIMessage))


def _trim_calls(ai: AIMessage, keep: int) -> AIMessage:
    """Enforce the call budget even if the model asks for more in one turn."""
    if len(ai.tool_calls) <= keep:
        return ai
    kept = ai.tool_calls[:keep]
    ids = {tc["id"] for tc in kept}
    content = ai.content
    if isinstance(content, list):  # Anthropic puts tool_use blocks in content too
        content = [b for b in content if not (isinstance(b, dict) and b.get("type") == "tool_use" and b.get("id") not in ids)]
    return AIMessage(content=content, tool_calls=kept, id=ai.id)


def gather(state: ScoutState) -> dict[str, Any]:
    plan = state["search_plan"]
    req = state["request"]
    history = state.get("messages", [])
    used = tool_calls_used(history)
    system = SystemMessage(load_prompt("gather").format(
        plan=plan.model_dump_json(indent=1), target=plan.target_postings, budget=TOOL_CALL_BUDGET, used=used))
    new_msgs: list = []
    if not history:
        where = plan.where or ADZUNA_COUNTRIES.get(plan.country, (plan.country,))[0]
        first = HumanMessage(f"Collect job postings for '{req.role}' in {where}. Attempt {state.get('fetch_attempt', 0) + 1}.")
        new_msgs.append(first)
        history = [first]
    model, name = tool_model([search_jobs])
    warnings: list[str] = []
    try:
        ai = model.invoke([system, *history])
    except Exception as exc:  # both models failed: degrade to the deterministic policy
        warnings.append(f"Tool-calling LLM failed ({exc.__class__.__name__}); used the scripted fetch policy.")
        ai, name = ScriptedToolCaller().invoke([system, *history]), OFFLINE
    ai = _trim_calls(ai, max(TOOL_CALL_BUDGET - used, 0))
    new_msgs.append(ai)
    return {"messages": new_msgs, "warnings": warnings, "models_used": [name]}


def tools(state: ScoutState) -> dict[str, Any]:
    out = _tool_node.invoke({"messages": state["messages"]})
    msgs = out["messages"] if isinstance(out, dict) else out
    attempt = state.get("fetch_attempt", 0)
    events = []
    for m in msgs:
        art = getattr(m, "artifact", None)
        if isinstance(art, dict) and "event" in art:
            events.append(FetchEvent(attempt=attempt, **art["event"]))
        elif isinstance(m, ToolMessage):
            events.append(FetchEvent(attempt=attempt, query="?", where="", country="", page=0, status="error",
                                     error=str(m.content)[:200]))
    warnings = [f"search_jobs '{e.query}' page {e.page} failed: {e.error}" for e in events if e.status == "error"]
    return {"messages": msgs, "fetch_log": events, "warnings": warnings}


def to_posting(r: dict, query: str) -> Posting:
    created = None
    if r.get("created"):
        try:
            created = datetime.fromisoformat(str(r["created"]).replace("Z", "+00:00"))
        except ValueError:
            created = None
    loc = r.get("location") or {}
    return Posting(
        id=str(r.get("id")), title=(r.get("title") or "").replace("<strong>", "").replace("</strong>", "").strip(),
        company=(r.get("company") or {}).get("display_name") or "Unknown",
        location=loc.get("display_name") or "", area=loc.get("area") or [], created=created,
        salary_min=r.get("salary_min"), salary_max=r.get("salary_max"),
        salary_is_predicted=str(r.get("salary_is_predicted", "0")) == "1",
        description=(r.get("description") or "").replace("<strong>", "").replace("</strong>", ""),
        contract_time=r.get("contract_time"), contract_type=r.get("contract_type"),
        category=(r.get("category") or {}).get("label"), redirect_url=r.get("redirect_url"), source_query=query,
    )


def collect(state: ScoutState) -> dict[str, Any]:
    plan = state["search_plan"]
    new: dict[str, Posting] = {}
    n_raw = 0
    totals: dict[str, int] = {}  # Adzuna's page-1 total per distinct query
    for m in state.get("messages", []):
        art = getattr(m, "artifact", None)
        if not isinstance(m, ToolMessage) or not isinstance(art, dict):
            continue
        ev = art.get("event", {})
        for r in art.get("results", []) or []:
            if r.get("id") is None:
                continue
            p = to_posting(r, ev.get("query", ""))
            new.setdefault(p.id, p)
            n_raw += 1
        if ev.get("page") == 1 and art.get("count") is not None:
            q = str(ev.get("query", "")).lower()
            totals[q] = max(totals.get(q, 0), int(art["count"]))
    market = sum(totals.values()) if totals else None
    every = {**state.get("postings", {}), **new}
    kept, removed = dedupe(list(every.values()))
    relevant = [p.id for p in kept if is_relevant(p.title, plan.title_variants, plan.exclude_terms)]
    return {"postings": new, "n_fetched": state.get("n_fetched", 0) + n_raw, "relevant_ids": relevant,
            "dedupe_removed": removed, "market_count": market}


def broaden(state: ScoutState) -> dict[str, Any]:
    attempt = state.get("fetch_attempt", 0) + 1
    plan = state["search_plan"].model_copy(deep=True)
    country = ADZUNA_COUNTRIES.get(plan.country, (plan.country.upper(),))[0]
    found = len(state.get("relevant_ids", []))
    if attempt == 1:
        stripped = [" ".join(w for w in v.split() if w.lower().strip(".") not in SENIORITY_WORDS) or v for v in plan.title_variants]
        plan.title_variants = list(dict.fromkeys(stripped + plan.broader_titles))[:5]
        plan.max_days_old = max(plan.max_days_old, 60)
        if plan.where:
            plan.distance_km = max(plan.distance_km or 0, 50)
        note = (f"Only {found} relevant postings on the first search, so it was broadened (retry 1): titles "
                f"{', '.join(plan.title_variants)}; window widened to {plan.max_days_old} days"
                f"{'; radius 50 km' if plan.where else ''}.")
    else:
        old = plan.where or f"all of {country}"
        new_where, _ = widen_location(plan.where, plan.country) if plan.where else ("", "country")
        plan.where, plan.distance_km = new_where, None
        plan.max_days_old = max(plan.max_days_old, 90)
        note = (f"Still only {found} relevant postings, so the search was broadened again (retry 2): location widened from "
                f"{old} to {new_where or 'all of ' + country}; window widened to {plan.max_days_old} days.")
    if attempt >= MAX_FETCH_RETRIES:
        note += " This is the last retry; the brief continues with whatever it finds."
    return {"search_plan": plan, "fetch_attempt": attempt, "assumptions": [note],
            "messages": [RemoveMessage(id=REMOVE_ALL_MESSAGES)]}
