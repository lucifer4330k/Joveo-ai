"""Guards for a public deployment: auth, limits, input validation, leak-free errors."""
import base64
import time

import pytest
from fastapi.testclient import TestClient

import app.api as api
from scout.analysis import skills
from scout.render import _t
from scout.tools import adzuna


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setattr(api, "BASIC_AUTH", "")
    monkeypatch.setattr(api, "MAX_ACTIVE_RUNS", 3)
    monkeypatch.setattr(api, "RUNS_PER_HOUR", 30)
    api._started.clear()
    return TestClient(api.app)


def _wait(client, tid, timeout=30):
    end = time.time() + timeout
    while time.time() < end:
        run = api.RUNS.get(tid)
        if run and run.status != "running":
            return run
        time.sleep(0.1)
    raise AssertionError("run did not finish")


def test_basic_auth_required_when_configured(client, monkeypatch):
    monkeypatch.setattr(api, "BASIC_AUTH", "ops:s3cret-pass")
    assert client.get("/api/meta").status_code == 401
    assert client.get("/api/health").status_code == 200  # platform health checks stay open
    bad = base64.b64encode(b"ops:wrong").decode()
    assert client.get("/api/meta", headers={"Authorization": f"Basic {bad}"}).status_code == 401
    assert client.get("/api/meta", headers={"Authorization": "Basic !!notbase64"}).status_code == 401
    good = base64.b64encode(b"ops:s3cret-pass").decode()
    assert client.get("/api/meta", headers={"Authorization": f"Basic {good}"}).status_code == 200


def test_security_headers_and_no_docs(client):
    r = client.get("/")
    assert "frame-ancestors 'none'" in r.headers["content-security-policy"]
    assert r.headers["x-content-type-options"] == "nosniff"
    assert client.get("/openapi.json").status_code in (401, 404)
    assert client.get("/docs").status_code in (401, 404)


def test_thread_ids_are_validated(client):
    assert client.get("/api/runs/sample-01").status_code == 422
    assert client.get("/api/runs/web-abc").status_code == 422
    assert client.get(f"/api/runs/web-{'0' * 32}").status_code == 404
    assert client.get(f"/api/runs/web-{'0' * 32}/events?after=-1").status_code == 422


def test_user_id_and_body_size_are_validated(client):
    assert client.post("/api/runs", json={"request": "Data Analyst, Pune", "user_id": "a.b/c"}).status_code == 422
    big = {"value": "x" * (api.MAX_BODY_BYTES + 10)}
    assert client.post(f"/api/runs/web-{'0' * 32}/resume", json=big).status_code == 413


def test_concurrency_cap_and_hourly_budget(client, monkeypatch):
    monkeypatch.setattr(api, "MAX_ACTIVE_RUNS", 0)
    r = client.post("/api/runs", json={"request": "Data Analyst, Pune"})
    assert r.status_code == 503 and r.headers["retry-after"]
    monkeypatch.setattr(api, "MAX_ACTIVE_RUNS", 3)
    monkeypatch.setattr(api, "RUNS_PER_HOUR", 0)
    assert client.post("/api/runs", json={"request": "Data Analyst, Pune"}).status_code == 429


def test_run_ids_are_unguessable_and_run_completes(client):
    r = client.post("/api/runs", json={"request": "Data Analyst, Bangalore", "auto_approve": True})
    tid = r.json()["thread_id"]
    assert len(tid) == len("web-") + 32
    assert _wait(client, tid).status == "done"
    assert client.get(f"/api/runs/{tid}/brief.json").status_code == 200


def test_resume_rejected_while_running(client):
    tid = f"web-{'1' * 32}"
    api.RUNS[tid] = api.Run("u")  # status "running"
    try:
        assert client.post(f"/api/runs/{tid}/resume", json={"value": "x"}).status_code == 409
    finally:
        del api.RUNS[tid]


def test_server_errors_do_not_leak_details(client, monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("app_key=SUPERSECRET in some URL")
    monkeypatch.setattr(api.graph, "stream", boom)
    tid = client.post("/api/runs", json={"request": "Data Analyst, Pune"}).json()["thread_id"]
    run = _wait(client, tid)
    assert run.status == "failed"
    assert "SUPERSECRET" not in str(run.events)


def test_tool_arguments_are_clamped_and_errors_redacted(monkeypatch):
    seen = {}

    def fake_search(what, where, country, page, max_days_old, what_exclude=None):
        seen.update(page=page, days=max_days_old, what=what)
        return {"count": 0, "results": []}

    monkeypatch.setattr(adzuna.demo_market, "search", fake_search)
    adzuna.run_search("x" * 500, "", "IN", page=9999, max_days_old=-5)
    assert seen == {"page": 10, "days": 1, "what": "x" * 100}
    monkeypatch.setenv("ADZUNA_APP_KEY", "k3y-value")
    assert adzuna._redact("GET /search?app_key=k3y-value failed") == "GET /search?app_key=*** failed"


def test_learned_aliases_reject_junk_and_never_override_builtin(tmp_path, monkeypatch):
    monkeypatch.setattr(skills, "_LEARNED_FILE", tmp_path / "learned.json")
    skills.save_learned({"py": "<script>alert(1)</script>", "python": "Malware", "pgsql": "PostgreSQL"})
    learned = skills._read_learned()
    assert "py" not in learned and learned["pgsql"] == "PostgreSQL"
    assert skills.load_aliases()["python"] != "Malware"  # curated table wins


def test_markdown_escapes_html():
    assert _t('<img src=x onerror="alert(1)">\nnext') == '&lt;img src=x onerror="alert(1)"&gt; next'
