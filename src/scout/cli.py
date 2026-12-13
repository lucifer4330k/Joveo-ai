"""Command-line driver: `python -m scout "Data Analyst, Bangalore"`.

Streams node progress, prints the questions at each interrupt, resumes with
Command(resume=...) on the same thread, and can save the brief and a
transcript to a folder (that is how the samples/ were produced).
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
import uuid
from pathlib import Path
from typing import Any, Callable

NODE_LABELS = {
    "intake": "Reading the request", "clarify": "Merging your answers", "plan_search": "Planning the search",
    "approve_plan": "Plan reviewed", "gather": "Model choosing searches", "tools": "Calling the jobs API",
    "collect": "Deduplicating and filtering", "broaden": "Broadening the search", "analyse_batch": "Analysing a batch",
    "aggregate": "Computing statistics", "write_brief": "Writing the brief", "validate_brief": "Checking every number",
    "finalize": "Finalising",
}

C = {"dim": "\033[2m", "b": "\033[1m", "cyan": "\033[36m", "green": "\033[32m", "yellow": "\033[33m",
     "red": "\033[31m", "mag": "\033[35m", "x": "\033[0m"}


def _c(text: str, *styles: str) -> str:
    if not sys.stdout.isatty() or os.getenv("NO_COLOR"):
        return text
    return "".join(C[s] for s in styles) + text + C["x"]


def describe(node: str, update: Any) -> str:
    """One human line per node update."""
    u = update if isinstance(update, dict) else {}
    if node == "intake" and u.get("request"):
        r = u["request"]
        extra = "" if u["clarity"].is_clear else f" → {len(u['clarity'].questions)} question(s)"
        return f"role={r.role!r} location={r.location!r} ({r.location_scope}, {r.country_code}){extra}"
    if node == "plan_search" and u.get("search_plan"):
        p = u["search_plan"]
        return f"{', '.join(p.title_variants)} | where={p.where or 'whole country'} | {p.max_days_old} days"
    if node == "gather":
        msgs = u.get("messages", [])
        calls = [tc for m in msgs for tc in getattr(m, "tool_calls", [])]
        if calls:
            return "; ".join(f"search_jobs({c['args'].get('what')!r}, page {c['args'].get('page', 1)})" for c in calls)
        txt = next((m.content for m in msgs if getattr(m, "content", None)), "")
        return f"done: {str(txt)[:90]}" if txt else "done"
    if node == "tools":
        return "; ".join(f"{e.query!r} p{e.page}: {e.results} results" + (f" [{e.status}]" if e.status != "ok" else "")
                         for e in u.get("fetch_log", []))
    if node == "collect":
        return f"{len(u.get('relevant_ids', []))} relevant after dedupe ({u.get('dedupe_removed', 0)} duplicates removed)"
    if node == "broaden":
        return (u.get("assumptions") or [""])[0][:140]
    if node == "analyse_batch":
        b = (u.get("batch_results") or [None])[0]
        return f"batch {b.batch_id}: {len(b.items)} postings {'ok' if b.ok else 'FAILED'}" if b else ""
    if node == "aggregate" and u.get("stats"):
        s = u["stats"]
        return f"{s.n_relevant} relevant, {len(s.facts)} facts, outlook {s.outlook.rating if s.outlook else '-'}"
    if node == "clarify":
        r = u.get("request")
        return f"answers merged: role={r.role!r} location={r.location!r}" if r else "answers merged"
    if node == "approve_plan":
        return "plan approved"
    if node == "write_brief" and u.get("brief"):
        return f"draft with {len(u['brief'].insights)} insight(s)"
    if node == "finalize" and u.get("brief"):
        return f"brief ready: outlook {u['brief'].hiring_outlook.rating.value}"
    if node == "validate_brief":
        errs = u.get("brief_errors") or []
        return "all numbers trace to the data" if not errs else f"{len(errs)} issue(s) → regenerate"
    return ""


def ask_clarify(payload: dict, read: Callable[[str], str]) -> list[str]:
    print()
    print(_c(f"  ⏸  The agent needs a little more detail (round {payload['round']} of {payload['max_rounds']})", "b", "yellow"))
    answers = []
    for i, q in enumerate(payload["questions"], 1):
        answers.append(read(_c(f"  Q{i}. {q}\n  > ", "cyan")).strip())
    return answers


def ask_plan(payload: dict, read: Callable[[str], str]) -> dict:
    print()
    print(_c("  ⏸  Review the search plan before any API quota is spent", "b", "yellow"))
    if payload.get("error"):
        print(_c(f"  ✗ Your last edit was rejected: {payload['error']}", "red"))
    print(_c(json.dumps(payload["plan"], indent=2), "dim"))
    ans = read(_c("  Approve? [Enter = approve, or paste a JSON object of fields to change]\n  > ", "cyan")).strip()
    if not ans or ans.lower() in {"y", "yes", "approve", "ok"}:
        return {"action": "approve"}
    try:
        return {"action": "edit", "plan": json.loads(ans)}
    except json.JSONDecodeError:
        return {"action": "edit", "plan": ans}  # re-interrupts with a validation error


def run(request: str, *, auto_approve: bool = False, thread_id: str | None = None, user_id: str = "cli-user",
        answers: list | None = None, out_dir: str | None = None, persist: bool = True, quiet: bool = False) -> dict:
    """Drive one run to completion. `answers` scripts the pauses (for samples/tests)."""
    from langgraph.types import Command

    from .config import RECURSION_LIMIT, data_source_label, model_label
    from .graph import compile_graph, sqlite_checkpointer, sqlite_store

    graph = compile_graph(sqlite_checkpointer(), sqlite_store()) if persist else compile_graph()
    thread_id = thread_id or f"run-{uuid.uuid4().hex[:8]}"
    config = {"configurable": {"thread_id": thread_id, "user_id": user_id}, "recursion_limit": RECURSION_LIMIT}
    scripted = list(answers or [])
    transcript: list[str] = [f"# Transcript: {request}", "", f"- thread_id: `{thread_id}`",
                             f"- model: {model_label()}", f"- data source: {data_source_label()}", ""]

    def read(prompt: str) -> str:
        if scripted:
            a = scripted.pop(0)
            text = a if isinstance(a, str) else json.dumps(a)
            print(prompt + text)
            return text
        try:
            return input(prompt)
        except EOFError:  # piped input ran out: treat as "no answer"
            print()
            return ""

    say = (lambda *_a, **_k: None) if quiet else print
    say(_c(f"\n  Talent Market Scout  ·  {request}", "b", "mag"))
    say(_c(f"  model: {model_label()}  ·  data: {data_source_label()}  ·  thread: {thread_id}\n", "dim"))

    payload_in: Any = {"raw_request": request, "auto_approve": auto_approve}
    t0 = time.monotonic()
    while True:
        interrupt_payload = None
        for chunk in graph.stream(payload_in, config, stream_mode="updates"):
            for node, update in chunk.items():
                if node == "__interrupt__":
                    interrupt_payload = update[0].value
                    continue
                detail = describe(node, update)
                say(f"  {_c('●', 'green')} {_c(NODE_LABELS.get(node, node).ljust(28), 'b')} {_c(detail, 'dim')}")
                transcript.append(f"- **{node}**: {detail}")
        if interrupt_payload is None:
            break
        if interrupt_payload["type"] == "clarify":
            ans = ask_clarify(interrupt_payload, read)
            transcript += ["", f"**Paused (clarify, round {interrupt_payload['round']})**", ""]
            transcript += [f"- Q: {q}\n  - A: {a}" for q, a in zip(interrupt_payload["questions"], ans)]
            transcript.append("")
            payload_in = Command(resume=ans)
        else:
            ans = ask_plan(interrupt_payload, read)
            transcript += ["", "**Paused (approve plan)**", "", f"```json\n{json.dumps(interrupt_payload['plan'], indent=2)}\n```",
                           f"- Response: `{json.dumps(ans)}`", ""]
            payload_in = Command(resume=ans)
        say()

    state = graph.get_state(config).values
    brief, md = state["brief"], state["brief_markdown"]
    say(_c(f"\n  ✓ Brief ready in {time.monotonic() - t0:.1f}s\n", "b", "green"))
    say(md)
    if out_dir:
        out = Path(out_dir)
        out.mkdir(parents=True, exist_ok=True)
        (out / "brief.json").write_text(brief.model_dump_json(indent=2), encoding="utf-8")
        (out / "brief.md").write_text(md, encoding="utf-8")
        (out / "transcript.md").write_text("\n".join(transcript) + "\n", encoding="utf-8")
        say(_c(f"  Saved brief.json, brief.md and transcript.md to {out}", "dim"))
    return state


def main(argv: list[str] | None = None) -> None:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(prog="scout", description="Talent Market Scout: hiring request -> market brief")
    ap.add_argument("request", nargs="?", help='e.g. "Data Analyst, Bangalore"')
    ap.add_argument("--auto-approve", action="store_true", help="skip the search-plan approval pause")
    ap.add_argument("--thread", help="thread id (reuse to inspect a run)")
    ap.add_argument("--user", default="cli-user", help="user id for remembered preferences")
    ap.add_argument("--out", help="folder to save brief.json, brief.md and transcript.md")
    ap.add_argument("--answers", help="JSON list of scripted answers for the pauses")
    ap.add_argument("--offline", action="store_true", help="force demo data and the offline heuristics")
    ap.add_argument("--memory", action="store_true", help="in-memory checkpointer and store (nothing on disk)")
    ap.add_argument("--graph", action="store_true", help="print the graph as Mermaid and exit")
    args = ap.parse_args(argv)
    if args.offline:
        os.environ["SCOUT_OFFLINE"] = "1"
    if args.graph:
        from .graph import mermaid
        print(mermaid())
        return
    request = args.request or input("Hiring request (role, location): ").strip()
    if not request:
        ap.error("a hiring request is required")
    try:
        run(request, auto_approve=args.auto_approve, thread_id=args.thread, user_id=args.user,
            answers=json.loads(args.answers) if args.answers else None, out_dir=args.out, persist=not args.memory)
    except KeyboardInterrupt:
        print("\n  Stopped. The run is checkpointed; nothing was lost.")


if __name__ == "__main__":
    main()
