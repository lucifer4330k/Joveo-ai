"""Human-in-the-loop: pause, resume on the same thread, and edge cases end to end."""
from langgraph.store.memory import InMemoryStore
from langgraph.types import Command

from scout.graph import compile_graph
from scout.schemas import MarketBrief


def drive(graph, cfg, request, answers, auto=True):
    r = graph.invoke({"raw_request": request, "auto_approve": auto}, cfg)
    pauses = []
    for a in answers:
        if "__interrupt__" not in r:
            break
        pauses.append(r["__interrupt__"][0].value)
        r = graph.invoke(Command(resume=a), cfg)
    assert "__interrupt__" not in r, "run should have finished"
    return r, pauses


def test_clear_request_goes_straight_through(graph, cfg):
    r = graph.invoke({"raw_request": "Data Analyst, Bangalore", "auto_approve": True}, cfg)
    assert "__interrupt__" not in r
    b = MarketBrief.model_validate(r["brief"].model_dump())
    assert 3 <= len(b.insights) <= 8
    assert {i.dimension for i in b.insights} == {"demand", "compensation", "skills"}
    assert all(i.evidence_count >= 0 and i.sample_posting_ids for i in b.insights)
    assert b.run_notes.questions_and_answers == []
    assert r["brief_markdown"].startswith("# Talent Market Brief")


def test_ambiguous_request_pauses_and_resumes_same_thread(graph, cfg):
    r = graph.invoke({"raw_request": "Engineer, Texas", "auto_approve": True}, cfg)
    payload = r["__interrupt__"][0].value
    assert payload["type"] == "clarify" and 1 <= len(payload["questions"]) <= 3
    # the paused state is checkpointed: resume purely from the thread id
    assert graph.get_state(cfg).next == ("clarify",)
    r = graph.invoke(Command(resume=["civil", "the whole state"]), cfg)
    assert r["request"].role == "Civil Engineer"
    assert r["brief"].role == "Civil Engineer"
    assert len(r["qa_log"]) == 2


def test_vague_answers_twice_fall_back_to_default(graph, cfg):
    r, pauses = drive(graph, cfg, "Engineer, Texas", [["not sure", "any"], ["idk", "whatever"]])
    assert len(pauses) == 2 and pauses[1]["round"] == 2
    assert r["request"].role == "Software Engineer"
    assumptions = " ".join(r["brief"].run_notes.assumptions)
    assert "most common reading" in assumptions and "whole state" in assumptions


def test_resume_accepts_single_string(graph, cfg):
    r, _ = drive(graph, cfg, "Engineer, Texas", ["mechanical, cover the whole state"])
    assert r["request"].role == "Mechanical Engineer"


def test_plan_approval_bad_edit_reinterrupts(graph, cfg):
    r = graph.invoke({"raw_request": "Data Scientist, Pune", "auto_approve": False}, cfg)
    assert r["__interrupt__"][0].value["type"] == "approve_plan"
    r = graph.invoke(Command(resume={"action": "edit", "plan": {"max_days_old": "soon"}}), cfg)
    p = r["__interrupt__"][0].value
    assert p["type"] == "approve_plan" and "max_days_old" in p["error"]
    r = graph.invoke(Command(resume={"action": "edit", "plan": {"max_days_old": 45}}), cfg)
    assert "__interrupt__" not in r and r["search_plan"].max_days_old == 45


def test_niche_role_broadens_twice_and_says_so(graph, cfg):
    r = graph.invoke({"raw_request": "Underwater Welder, Mysore", "auto_approve": True}, cfg)
    assert r["fetch_attempt"] == 2
    notes = " ".join(r["brief"].run_notes.assumptions)
    assert "retry 1" in notes and "retry 2" in notes
    assert all(i.confidence.value != "High" for i in r["brief"].insights)


def test_unsupported_country_ends_in_honest_brief(graph, cfg):
    r, pauses = drive(graph, cfg, "Data Analyst, Dubai", [["no idea"], ["dunno"]])
    assert pauses and "not cover" in pauses[0]["questions"][0]
    b = r["brief"]
    assert b.run_notes.postings_analysed == 0
    assert "not covered" in b.summary
    assert b.hiring_outlook.rating.value == "Hard to fill"
    assert b.recommendations.salary_band is None


def test_store_remembers_currency_across_runs():
    store = InMemoryStore()
    g = compile_graph(store=store)
    g.invoke({"raw_request": "Data Analyst, Bangalore, pay in USD", "auto_approve": True},
             {"configurable": {"thread_id": "a", "user_id": "same-user"}})
    r = g.invoke({"raw_request": "Data Analyst, Mumbai", "auto_approve": True},
                 {"configurable": {"thread_id": "b", "user_id": "same-user"}})
    assert r["request"].currency == "USD"
    assert r["brief"].recommendations.salary_band.currency == "USD"
    assert any("remembered preference" in a for a in r["brief"].run_notes.assumptions)
