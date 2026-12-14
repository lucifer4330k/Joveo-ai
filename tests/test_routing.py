"""Each conditional edge returns the right branch for crafted states."""
from langchain_core.messages import AIMessage
from langgraph.types import Send

from scout.config import MAX_BRIEF_ATTEMPTS, MAX_CLARIFY_ROUNDS, TOOL_CALL_BUDGET
from scout.graph import route_after_intake, route_after_plan, route_brief, route_enough, route_tools
from scout.schemas import ClarityAssessment, HiringRequest, Posting, SearchPlan, UserPrefs

PLAN = SearchPlan(title_variants=["Data Analyst"], where="Pune", country="in")


def test_route_after_intake():
    unclear = ClarityAssessment(is_clear=False, questions=["?"])
    assert route_after_intake({"clarity": unclear, "clarify_rounds": 0}) == "clarify"
    assert route_after_intake({"clarity": unclear, "clarify_rounds": MAX_CLARIFY_ROUNDS}) == "plan_search"
    assert route_after_intake({"clarity": ClarityAssessment(is_clear=True)}) == "plan_search"


def test_route_after_plan():
    assert route_after_plan({"auto_approve": True}) == "gather"
    assert route_after_plan({"user_prefs": UserPrefs(auto_approve=True)}) == "approve_plan"
    assert route_after_plan({}) == "approve_plan"


def test_route_tools_budget():
    call = {"name": "search_jobs", "args": {}, "id": "x", "type": "tool_call"}
    assert route_tools({"messages": [AIMessage("", tool_calls=[call])]}) == "tools"
    assert route_tools({"messages": [AIMessage("done")]}) == "collect"
    over = [AIMessage("", tool_calls=[{**call, "id": str(i)}]) for i in range(TOOL_CALL_BUDGET + 1)]
    assert route_tools({"messages": over}) == "collect"


def _state(n, attempt, country="in"):
    postings = {str(i): Posting(id=str(i), title="Data Analyst") for i in range(n)}
    return {"relevant_ids": list(postings), "postings": postings, "fetch_attempt": attempt,
            "search_plan": PLAN.model_copy(update={"country": country}), "request": HiringRequest(role="Data Analyst")}


def test_route_enough_broadens_then_gives_up():
    assert route_enough(_state(5, 0)) == "broaden"
    assert route_enough(_state(5, 1)) == "broaden"
    sends = route_enough(_state(5, 2))
    assert isinstance(sends, list) and isinstance(sends[0], Send)


def test_route_enough_fans_out_over_200_postings():
    sends = route_enough(_state(230, 0))
    assert [s.node for s in sends] == ["analyse_batch"] * 5  # 50+50+50+50+30, all in parallel
    seen = [p["id"] for s in sends for p in s.arg["postings"]]
    assert sorted(seen, key=int) == [str(i) for i in range(230)]  # every posting once, none lost


def test_route_enough_zero_and_unsupported():
    assert route_enough(_state(0, 2)) == "aggregate"
    assert route_enough(_state(0, 0, country="")) == "aggregate"


def test_route_enough_batches_over_200():
    sends = route_enough(_state(230, 0))
    assert len(sends) == 5
    assert [len(s.arg["postings"]) for s in sends] == [50, 50, 50, 50, 30]


def test_route_brief():
    assert route_brief({"brief_errors": ["x"], "brief_attempts": 1}) == "write_brief"
    assert route_brief({"brief_errors": ["x"], "brief_attempts": MAX_BRIEF_ATTEMPTS}) == "finalize"
    assert route_brief({"brief_errors": [], "brief_attempts": 1}) == "finalize"
