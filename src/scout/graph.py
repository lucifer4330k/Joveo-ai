"""StateGraph wiring: 13 nodes, 5 routers, 2 interrupts.

Every routing decision is a router function below; nodes never decide where
the run goes next. Every loop has a counter in state, so no run can cycle
forever.
"""
from __future__ import annotations

import sqlite3
from typing import Literal, Optional

from langchain_core.messages import AIMessage
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.checkpoint.serde.jsonplus import JsonPlusSerializer
from langgraph.graph import END, START, StateGraph
from langgraph.store.base import BaseStore
from langgraph.store.memory import InMemoryStore
from langgraph.types import Send

from . import schemas
from .knowledge import ADZUNA_COUNTRIES
from .config import BATCH_SIZE, DATA_DIR, MAX_BRIEF_ATTEMPTS, MAX_CLARIFY_ROUNDS, MAX_FETCH_RETRIES, TOOL_CALL_BUDGET
from .nodes.analyse import aggregate, analyse_batch, compact
from .nodes.brief import finalize, validate_brief, write_brief
from .nodes.gather import broaden, collect, gather, tool_calls_used, tools
from .nodes.intake import clarify, intake
from .nodes.plan import approve_plan, plan_search
from .state import ScoutState

# ---------------------------------------------------------------------------
# Routers
# ---------------------------------------------------------------------------


def route_after_intake(state: ScoutState) -> Literal["clarify", "plan_search"]:
    """Decision 1: request clear? Ask (at most twice) or plan."""
    clarity = state["clarity"]
    if not clarity.is_clear and state.get("clarify_rounds", 0) < MAX_CLARIFY_ROUNDS:
        return "clarify"
    return "plan_search"


def route_after_plan(state: ScoutState) -> Literal["approve_plan", "gather"]:
    # The per-run choice decides; the stored preference only records the last one,
    # so ticking "skip review" once never silently disables review for good.
    if state.get("auto_approve"):
        return "gather"
    return "approve_plan"


def route_tools(state: ScoutState) -> Literal["tools", "collect"]:
    msgs = state.get("messages", [])
    last = msgs[-1] if msgs else None
    if isinstance(last, AIMessage) and last.tool_calls and tool_calls_used(msgs) <= TOOL_CALL_BUDGET:
        return "tools"
    return "collect"


def route_enough(state: ScoutState):
    """Decision 2: enough relevant postings? Broaden (at most twice) or fan out."""
    ids = state.get("relevant_ids", [])
    plan = state["search_plan"]
    if plan.country not in ADZUNA_COUNTRIES:  # broadening cannot help an uncovered country
        return "aggregate"
    if len(ids) < plan.min_relevant and state.get("fetch_attempt", 0) < MAX_FETCH_RETRIES:
        return "broaden"
    if not ids:
        return "aggregate"
    role = state["request"].role or ""
    batches = [ids[i:i + BATCH_SIZE] for i in range(0, len(ids), BATCH_SIZE)]
    return [Send("analyse_batch", {"batch_id": n, "target_role": role, "postings": compact(state["postings"], b)})
            for n, b in enumerate(batches)]


def route_brief(state: ScoutState) -> Literal["write_brief", "finalize"]:
    if state.get("brief_errors") and state.get("brief_attempts", 0) < MAX_BRIEF_ATTEMPTS:
        return "write_brief"
    return "finalize"


# ---------------------------------------------------------------------------
# Build & compile
# ---------------------------------------------------------------------------


def build_graph() -> StateGraph:
    g = StateGraph(ScoutState)
    g.add_node("intake", intake)
    g.add_node("clarify", clarify)
    g.add_node("plan_search", plan_search)
    g.add_node("approve_plan", approve_plan)
    g.add_node("gather", gather)
    g.add_node("tools", tools)
    g.add_node("collect", collect)
    g.add_node("broaden", broaden)
    g.add_node("analyse_batch", analyse_batch)
    g.add_node("aggregate", aggregate)
    g.add_node("write_brief", write_brief)
    g.add_node("validate_brief", validate_brief)
    g.add_node("finalize", finalize)

    g.add_edge(START, "intake")
    g.add_conditional_edges("intake", route_after_intake, ["clarify", "plan_search"])
    g.add_edge("clarify", "intake")
    g.add_conditional_edges("plan_search", route_after_plan, ["approve_plan", "gather"])
    g.add_edge("approve_plan", "gather")
    g.add_conditional_edges("gather", route_tools, ["tools", "collect"])
    g.add_edge("tools", "gather")
    g.add_conditional_edges("collect", route_enough, ["broaden", "analyse_batch", "aggregate"])
    g.add_edge("broaden", "gather")
    g.add_edge("analyse_batch", "aggregate")
    g.add_edge("aggregate", "write_brief")
    g.add_edge("write_brief", "validate_brief")
    g.add_conditional_edges("validate_brief", route_brief, ["write_brief", "finalize"])
    g.add_edge("finalize", END)
    return g


def make_serde() -> JsonPlusSerializer:
    """Allow-list our own Pydantic models for checkpoint (de)serialisation."""
    allowed = [(m.__module__, m.__name__) for m in schemas.SERIALIZABLE_MODELS]
    return JsonPlusSerializer(allowed_msgpack_modules=allowed)


def sqlite_checkpointer(path=DATA_DIR / "checkpoints.sqlite") -> BaseCheckpointSaver:
    from langgraph.checkpoint.sqlite import SqliteSaver
    conn = sqlite3.connect(str(path), check_same_thread=False)
    return SqliteSaver(conn, serde=make_serde())


def sqlite_store(path=DATA_DIR / "memory.sqlite") -> BaseStore:
    from langgraph.store.sqlite import SqliteStore
    conn = sqlite3.connect(str(path), check_same_thread=False, isolation_level=None)
    store = SqliteStore(conn)
    store.setup()
    return store


def compile_graph(checkpointer: Optional[BaseCheckpointSaver] = None, store: Optional[BaseStore] = None):
    return build_graph().compile(checkpointer=checkpointer or InMemorySaver(serde=make_serde()),
                                 store=store if store is not None else InMemoryStore())


def mermaid() -> str:
    return build_graph().compile().get_graph().draw_mermaid()
