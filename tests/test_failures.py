"""Failure injection: API errors, rate limits, malformed LLM output, bad briefs."""
import httpx
import pytest

from scout import llm
from scout.nodes import brief as brief_mod
from scout.schemas import BriefDraft, InsightDraft
from scout.tools import adzuna


def test_api_down_whole_run_still_returns_brief(graph, cfg, monkeypatch):
    monkeypatch.setattr(adzuna, "run_search",
                        lambda *a, **k: ({"count": 0, "results": []}, "error", "HTTP 503"))
    r = graph.invoke({"raw_request": "Data Analyst, Bangalore", "auto_approve": True}, cfg)
    b = r["brief"]
    assert b.run_notes.postings_analysed == 0
    assert any("503" in w for w in b.run_notes.warnings)
    assert b.recommendations.salary_band is None


def test_tool_reports_errors_as_content_not_exceptions(monkeypatch):
    monkeypatch.setattr(adzuna, "run_search", lambda *a, **k: ({"count": 0, "results": []}, "error", "rate limited"))
    msg = adzuna.search_jobs.invoke({"name": "search_jobs", "args": {"what": "x", "where": "", "country": "in"},
                                     "id": "1", "type": "tool_call"})
    assert msg.content.startswith("ERROR") and msg.artifact["event"]["status"] == "error"


def test_client_retries_429_then_succeeds(monkeypatch, tmp_path):
    calls = {"n": 0}

    def handler(request):
        calls["n"] += 1
        if calls["n"] < 3:
            return httpx.Response(429)
        return httpx.Response(200, json={"count": 1, "results": [{"id": 1, "title": "Data Analyst"}]})

    client = adzuna.AdzunaClient("id", "key")
    client.http = httpx.Client(transport=httpx.MockTransport(handler))
    client.cache = adzuna.QueryCache(tmp_path / "c.sqlite")
    monkeypatch.setattr("tenacity.nap.time.sleep", lambda s: None)
    body, cached = client.search("Data Analyst", "Pune", "in")
    assert calls["n"] == 3 and body["count"] == 1 and not cached
    body2, cached2 = client.search("Data Analyst", "Pune", "in")
    assert cached2 and calls["n"] == 3  # second call served from cache


def test_client_gives_up_after_three_timeouts(monkeypatch, tmp_path):
    def handler(request):
        raise httpx.ReadTimeout("slow")

    client = adzuna.AdzunaClient("id", "key")
    client.http = httpx.Client(transport=httpx.MockTransport(handler))
    client.cache = adzuna.QueryCache(tmp_path / "c.sqlite")
    monkeypatch.setattr("tenacity.nap.time.sleep", lambda s: None)
    with pytest.raises(httpx.ReadTimeout):
        client.search("x", "", "in")


def test_rate_limiter_blocks_when_empty():
    rl = adzuna.RateLimiter(rate=2, per=60)
    assert rl.acquire() and rl.acquire()
    assert not rl.acquire(timeout=0.05)


def test_malformed_llm_output_falls_back(monkeypatch):
    """Primary and fallback both fail -> structured() raises; nodes degrade gracefully."""
    class Broken:
        def with_structured_output(self, *a, **k):
            return self

        def invoke(self, *a, **k):
            raise ValueError("not JSON")

    monkeypatch.setattr(llm, "llm_is_live", lambda: True)
    monkeypatch.setattr(llm, "chat_model", lambda model_id: Broken())
    with pytest.raises(RuntimeError):
        llm.structured(BriefDraft, "s", "u", lambda: None)


def test_llm_answer_from_fallback_model_is_used(monkeypatch):
    draft = BriefDraft(summary="A. B.", insights=[], recommended_title="t", lead_skills=[], outlook_reason="r")

    class Model:
        def __init__(self, ok):
            self.ok = ok

        def with_structured_output(self, *a, **k):
            return self

        def invoke(self, *a, **k):
            if not self.ok:
                raise ValueError("bad")
            return draft

    monkeypatch.setattr(llm, "llm_is_live", lambda: True)
    monkeypatch.setattr(llm, "chat_model", lambda model_id: Model(model_id == llm.FALLBACK_MODEL))
    out, used = llm.structured(BriefDraft, "s", "u", lambda: None)
    assert out is draft and used == llm.FALLBACK_MODEL


def test_brief_with_invented_numbers_is_regenerated_then_repaired(graph, cfg, monkeypatch):
    """The writer keeps citing a number not in STATS: validate loops twice, finalize drops it."""
    real = brief_mod._template
    calls = {"n": 0}

    def lying_writer(schema, system, user, offline):
        calls["n"] += 1
        d = real.__wrapped__(*()) if hasattr(real, "__wrapped__") else offline()
        d.insights.append(InsightDraft(stat_key="demand.relevant_postings", finding="There are 987654 open jobs."))
        d.insights.append(InsightDraft(stat_key="made.up", finding="Invented."))
        return d, "fake-llm"

    monkeypatch.setattr(brief_mod, "structured", lying_writer)
    r = graph.invoke({"raw_request": "Data Analyst, Bangalore", "auto_approve": True}, cfg)
    assert calls["n"] == 2  # first draft + one regeneration
    b = r["brief"]
    assert all("987654" not in i.finding for i in b.insights)
    assert all(i.stat_key != "made.up" for i in b.insights)
    assert any("dropped" in w for w in b.run_notes.warnings)
    assert 3 <= len(b.insights) <= 8


def test_failed_batch_is_skipped_not_fatal(graph, cfg, monkeypatch):
    from scout.nodes import analyse

    def boom(*a, **k):
        raise RuntimeError("model returned garbage")

    monkeypatch.setattr(analyse, "structured", boom)
    r = graph.invoke({"raw_request": "Software Engineer, Austin", "auto_approve": True}, cfg)
    assert any("skipped" in w for w in r["brief"].run_notes.warnings)
    assert r["brief"].run_notes.postings_analysed == 0
    assert r["stats"].n_relevant > 0
