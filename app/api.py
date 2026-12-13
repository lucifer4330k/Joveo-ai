"""FastAPI backend for the web UI.

POST /api/runs                 start a run          -> {thread_id}
GET  /api/runs/{id}/events     live progress (SSE)  -> node / interrupt / done / error events
POST /api/runs/{id}/resume     answer a pause       -> Command(resume=value) on the same thread
GET  /api/runs/{id}            status from the checkpointer (works after a server restart)
GET  /api/runs/{id}/brief.json | brief.md   downloads
GET  /api/meta                 model, data source, graph (Mermaid)

The graph runs in a worker thread; events are buffered per run so a browser
can reconnect at any time with ?after=N.

Guards for a public deployment: optional HTTP Basic auth, a cap on concurrent
runs, an hourly run budget, a request-size cap, unguessable run ids, security
headers, and error messages that never echo internal exception text.
shortcut: run buffers, the budget and the locks live in this process, so run
exactly one worker/instance; move them to Redis to scale out.
"""
from __future__ import annotations

import asyncio
import base64
import binascii
import json
import logging
import secrets
import threading
import time
import uuid
from collections import deque
from pathlib import Path
from typing import Annotated, Any, Optional

from fastapi import FastAPI, HTTPException, Path as PathParam, Query, Request
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from langgraph.types import Command
from pydantic import BaseModel, Field

from scout.cli import NODE_LABELS, describe
from scout.config import (
    BASIC_AUTH, ENABLE_DOCS, MAX_ACTIVE_RUNS, RECURSION_LIMIT, RUNS_PER_HOUR,
    data_source_label, jobs_are_live, llm_is_live, model_label,
)
from scout.graph import compile_graph, mermaid, sqlite_checkpointer, sqlite_store

log = logging.getLogger("scout.api")
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")

STATIC = Path(__file__).with_name("static")
MAX_BODY_BYTES = 32 * 1024
SSE_MAX_SECONDS = 15 * 60
RUN_TTL_SECONDS = 2 * 3600           # finished run buffers are dropped after this
THREAD_ID = r"^web-[0-9a-f]{32}$"    # 128-bit random id: the id is the capability to read a run
USER_ID = r"^[A-Za-z0-9_-]{1,64}$"

app = FastAPI(title="Talent Market Scout", version="1.0.0",
              docs_url="/docs" if ENABLE_DOCS else None, redoc_url=None,
              openapi_url="/openapi.json" if ENABLE_DOCS else None)
graph = compile_graph(sqlite_checkpointer(), sqlite_store())
if not BASIC_AUTH:
    log.warning("SCOUT_BASIC_AUTH is not set: anyone who can reach this server can start runs "
                "and spend your API quota. Set it before exposing the app publicly.")


# ---------------------------------------------------------------------------
# Middleware: auth, body size, security headers
# ---------------------------------------------------------------------------

_SECURITY_HEADERS = {
    "Content-Security-Policy": (
        "default-src 'self'; script-src 'self'; "
        "style-src 'self' 'unsafe-inline' https://fonts.googleapis.com; "  # inline style attrs drive the bars
        "font-src https://fonts.gstatic.com; img-src 'self' data:; connect-src 'self'; "
        "object-src 'none'; base-uri 'none'; form-action 'self'; frame-ancestors 'none'"),
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
    "Permissions-Policy": "camera=(), microphone=(), geolocation=()",
    "Strict-Transport-Security": "max-age=31536000; includeSubDomains",
}


def _authorised(header: Optional[str]) -> bool:
    if not BASIC_AUTH:
        return True
    if not header or not header.startswith("Basic "):
        return False
    try:
        given = base64.b64decode(header[6:], validate=True).decode("utf-8")
    except (binascii.Error, UnicodeDecodeError):
        return False
    return secrets.compare_digest(given.encode(), BASIC_AUTH.encode())


@app.middleware("http")
async def guard(request: Request, call_next):
    if request.url.path != "/api/health" and not _authorised(request.headers.get("authorization")):
        return Response("Authentication required.", status_code=401,
                        headers={"WWW-Authenticate": 'Basic realm="Talent Market Scout", charset="UTF-8"'})
    if request.method in ("POST", "PUT", "PATCH"):
        length = request.headers.get("content-length")
        if length is None or not length.isdigit():
            return JSONResponse({"detail": "Content-Length required."}, status_code=411)
        if int(length) > MAX_BODY_BYTES:
            return JSONResponse({"detail": "Request too large."}, status_code=413)
    response = await call_next(request)
    for k, v in _SECURITY_HEADERS.items():
        response.headers.setdefault(k, v)
    return response


# ---------------------------------------------------------------------------
# Runs
# ---------------------------------------------------------------------------


class Run:
    def __init__(self, user_id: str) -> None:
        self.events: list[dict] = []
        self.status = "running"
        self.user_id = user_id
        self.finished_at: Optional[float] = None
        self.lock = threading.Lock()

    def emit(self, event: dict) -> None:
        with self.lock:
            event["seq"] = len(self.events)
            self.events.append(event)


RUNS: dict[str, Run] = {}
RUNS_LOCK = threading.Lock()          # guards RUNS, the budget and run starts
_started: deque[float] = deque()      # start times inside the last hour


def _active() -> int:
    return sum(1 for r in RUNS.values() if r.status == "running")


def _evict(now: float) -> None:
    for tid in [t for t, r in RUNS.items() if r.finished_at and now - r.finished_at > RUN_TTL_SECONDS]:
        del RUNS[tid]


def _jsonable(x: Any) -> Any:
    return json.loads(json.dumps(x, default=lambda o: o.model_dump(mode="json") if hasattr(o, "model_dump") else str(o)))


def _extra(node: str, update: dict) -> dict:
    """Small structured payloads the UI animates (never raw postings)."""
    u = update if isinstance(update, dict) else {}
    out: dict[str, Any] = {}
    for k in ("clarify_rounds", "fetch_attempt", "brief_attempts"):
        if k in u:
            out[k] = u[k]
    if node == "gather":
        out["calls"] = [{"what": tc["args"].get("what"), "page": tc["args"].get("page", 1)}
                        for m in u.get("messages", []) for tc in getattr(m, "tool_calls", [])]
    if node == "tools":
        out["fetches"] = [e.model_dump(mode="json") for e in u.get("fetch_log", [])]
    if node == "collect":
        out["relevant"] = len(u.get("relevant_ids", []))
        out["duplicates"] = u.get("dedupe_removed", 0)
    if node == "analyse_batch" and u.get("batch_results"):
        b = u["batch_results"][0]
        out["batch"] = {"id": b.batch_id, "n": len(b.items), "ok": b.ok}
    if node == "validate_brief":
        out["errors"] = u.get("brief_errors") or []
    return out


def _config(thread_id: str, user_id: str = "web-user") -> dict:
    return {"configurable": {"thread_id": thread_id, "user_id": user_id}, "recursion_limit": RECURSION_LIMIT}


def _drive(thread_id: str, payload: Any) -> None:
    run = RUNS[thread_id]
    config = _config(thread_id, run.user_id)
    try:
        waiting = False
        for chunk in graph.stream(payload, config, stream_mode="updates"):
            for node, update in chunk.items():
                if node == "__interrupt__":
                    waiting = True
                    run.emit({"type": "interrupt", "payload": _jsonable(update[0].value)})
                    continue
                run.emit({"type": "node", "node": node, "label": NODE_LABELS.get(node, node),
                          "detail": describe(node, update), **_extra(node, update)})
        if waiting:
            run.status = "waiting_for_user"
        else:
            state = graph.get_state(config).values
            run.status = "done"
            run.emit({"type": "done", "brief": state["brief"].model_dump(mode="json"),
                      "markdown": state["brief_markdown"], "stats": _stats_view(state)})
    except Exception:  # report, never crash; details stay in the server log
        log.exception("run %s failed", thread_id)
        run.status = "failed"
        run.emit({"type": "error", "message": "The run failed on the server. Start it again; "
                                              "if it keeps failing, check the server log."})
    finally:
        run.finished_at = time.time()


def _stats_view(state: dict) -> dict:
    s = state.get("stats")
    if not s:
        return {}
    return {"recency": s.recency, "top_employers": [e.model_dump() for e in s.top_employers[:6]],
            "skills": [k.model_dump() for k in s.skills[:10]], "n_relevant": s.n_relevant,
            "n_analysed": s.n_analysed, "seniority_mix": s.seniority_mix, "work_mode_mix": s.work_mode_mix,
            "outlook": s.outlook.model_dump() if s.outlook else None,
            "comp": s.comp.model_dump() if s.comp else None, "market_count": s.market_count}


def _start(thread_id: str, payload: Any, user_id: str, *, new: bool) -> Run:
    """Start a worker, enforcing the concurrency cap and (for new runs) the hourly budget."""
    now = time.time()
    with RUNS_LOCK:
        _evict(now)
        if _active() >= MAX_ACTIVE_RUNS:
            raise HTTPException(503, "The server is busy with other runs. Try again in a minute.",
                                headers={"Retry-After": "30"})
        if new:
            while _started and now - _started[0] > 3600:
                _started.popleft()
            if len(_started) >= RUNS_PER_HOUR:
                raise HTTPException(429, "Hourly run limit reached. Try again later.",
                                    headers={"Retry-After": "600"})
            _started.append(now)
        run = RUNS.get(thread_id)
        if run is None:
            run = RUNS[thread_id] = Run(user_id)
        elif run.status == "running":
            raise HTTPException(409, "This run is already running.")
        run.status, run.finished_at = "running", None
    threading.Thread(target=_drive, args=(thread_id, payload), daemon=True, name=f"run-{thread_id}").start()
    return run


class StartRun(BaseModel):
    request: str = Field(min_length=2, max_length=300)
    auto_approve: bool = False
    user_id: str = Field("web-user", pattern=USER_ID)


class Resume(BaseModel):
    value: Any  # shape-checked by the graph node that interrupted; size capped by the middleware


ThreadId = Annotated[str, PathParam(pattern=THREAD_ID)]


@app.post("/api/runs")
def start_run(body: StartRun) -> dict:
    thread_id = f"web-{uuid.uuid4().hex}"
    _start(thread_id, {"raw_request": body.request.strip(), "auto_approve": body.auto_approve},
           body.user_id, new=True)
    return {"thread_id": thread_id}


@app.post("/api/runs/{thread_id}/resume")
def resume_run(thread_id: ThreadId, body: Resume) -> dict:
    run = RUNS.get(thread_id)
    user_id = run.user_id if run else "web-user"
    if run and run.status == "running":
        raise HTTPException(409, "This run is already running.")
    if not graph.get_state(_config(thread_id)).interrupts:
        raise HTTPException(409, "This run is not waiting for an answer.")
    run = _start(thread_id, Command(resume=body.value), user_id, new=False)
    return {"ok": True, "after": len(run.events)}


@app.get("/api/runs/{thread_id}/events")
async def events(thread_id: ThreadId, after: int = Query(0, ge=0)) -> StreamingResponse:
    run = RUNS.get(thread_id)
    if run is None:
        raise HTTPException(404, "Unknown run (the server may have restarted: use GET /api/runs/{id}).")

    async def stream():
        i, idle, deadline = after, 0, time.monotonic() + SSE_MAX_SECONDS
        while time.monotonic() < deadline:
            while i < len(run.events):
                yield f"data: {json.dumps(run.events[i], default=str)}\n\n"
                i += 1
            if run.status != "running" and i >= len(run.events):
                break
            idle += 1
            if idle % 100 == 0:
                yield ": keep-alive\n\n"
            await asyncio.sleep(0.08)
        yield "event: end\ndata: {}\n\n"

    return StreamingResponse(stream(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


@app.get("/api/runs/{thread_id}")
def get_run(thread_id: ThreadId) -> dict:
    snapshot = graph.get_state(_config(thread_id))
    if not snapshot.values:
        raise HTTPException(404, "Unknown run.")
    v = snapshot.values
    if snapshot.interrupts:
        return {"status": "waiting_for_user", "interrupt": _jsonable(snapshot.interrupts[0].value)}
    if v.get("brief_markdown"):
        return {"status": "done", "brief": v["brief"].model_dump(mode="json"), "markdown": v["brief_markdown"],
                "stats": _stats_view(v)}
    run = RUNS.get(thread_id)
    return {"status": run.status if run else "failed", "next": list(snapshot.next)}


def _brief_or_404(thread_id: str) -> dict:
    v = graph.get_state(_config(thread_id)).values
    if not v.get("brief_markdown"):
        raise HTTPException(404, "No finished brief for this run.")
    return v


@app.get("/api/runs/{thread_id}/brief.json")
def brief_json(thread_id: ThreadId) -> JSONResponse:
    v = _brief_or_404(thread_id)
    return JSONResponse(v["brief"].model_dump(mode="json"),
                        headers={"Content-Disposition": f'attachment; filename="brief-{thread_id}.json"'})


@app.get("/api/runs/{thread_id}/brief.md")
def brief_md(thread_id: ThreadId) -> PlainTextResponse:
    v = _brief_or_404(thread_id)
    return PlainTextResponse(v["brief_markdown"], media_type="text/markdown; charset=utf-8",
                             headers={"Content-Disposition": f'attachment; filename="brief-{thread_id}.md"'})


@app.get("/api/meta")
def meta() -> dict:
    return {"model": model_label(), "data_source": data_source_label(), "llm_live": llm_is_live(),
            "jobs_live": jobs_are_live(), "graph": mermaid()}


@app.get("/api/health")
def health() -> dict:
    return {"ok": True, "active_runs": _active()}


@app.get("/")
def index() -> FileResponse:
    return FileResponse(STATIC / "index.html")


app.mount("/static", StaticFiles(directory=STATIC), name="static")


def main(host: str = "127.0.0.1", port: Optional[int] = None) -> None:
    import os

    import uvicorn
    uvicorn.run(app, host=os.getenv("HOST", host), port=int(os.getenv("PORT", port or 8000)),
                proxy_headers=True, forwarded_allow_ips=os.getenv("FORWARDED_ALLOW_IPS", "127.0.0.1"))


if __name__ == "__main__":
    main()
