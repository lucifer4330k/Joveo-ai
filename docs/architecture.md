# Architecture

## Graph

To regenerate this diagram from the compiled graph, run `scout --graph`.

```mermaid
graph TD
    START([start]) --> intake
    intake -. route_after_intake: unclear and rounds < 2 .-> clarify
    clarify --> intake
    intake -. clear, or rounds used up .-> plan_search
    plan_search -. route_after_plan: review .-> approve_plan
    plan_search -. auto_approve .-> gather
    approve_plan --> gather
    gather -. route_tools: tool calls within budget .-> tools
    tools --> gather
    gather -. no calls / over budget .-> collect
    collect -. route_enough: < 30 relevant and attempts < 2 .-> broaden
    broaden --> gather
    collect -. Send per 50 postings .-> analyse_batch
    collect -. none relevant / country not covered .-> aggregate
    analyse_batch --> aggregate
    aggregate --> write_brief
    write_brief --> validate_brief
    validate_brief -. route_brief: errors and attempts < 2 .-> write_brief
    validate_brief -. ok, or attempts used .-> finalize
    finalize --> END([end])
```

## State

`ScoutState` is a `TypedDict` in [src/scout/state.py](../src/scout/state.py). Fields that several nodes, or parallel branches, write to have reducers:

| Field | Reducer | Why |
|---|---|---|
| `qa_log`, `assumptions`, `fetch_log`, `warnings`, `models_used` | `operator.add` | Append-only logs that feed the run notes |
| `batch_results` | `operator.add` | Parallel `analyse_batch` branches merge their output |
| `messages` | `add_messages` | The tool-calling conversation. `broaden` clears it with `RemoveMessage(REMOVE_ALL_MESSAGES)` so each attempt starts fresh. |
| `postings` | `merge_postings` | A dict keyed by posting id, merged across fetch attempts |
| `market_count` | `max_or_none` | Keeps the largest Adzuna total seen across attempts |

Everything else (request, plan, stats, brief, counters) is overwritten by the node that owns it. `analyse_batch` receives a private `BatchInput` through `Send`, so a branch never sees the whole state.

## Routers

| Router | Returns |
|---|---|
| `route_after_intake` | `clarify` if the request is unclear and fewer than `MAX_CLARIFY_ROUNDS` (2) rounds have been used; otherwise `plan_search` |
| `route_after_plan` | `gather` if this run was started with auto-approve; otherwise `approve_plan` |
| `route_tools` | `tools` if the last AI message has tool calls and the budget (6) is not exceeded; otherwise `collect` |
| `route_enough` | `aggregate` for a country Adzuna doesn't cover; `broaden` if relevant < `min_relevant` and attempts < 2; `aggregate` if nothing is relevant; otherwise a list of `Send("analyse_batch", ...)`, one per 50 postings |
| `route_brief` | `write_brief` again if validation found errors and attempts < 2; otherwise `finalize` |

## Interrupt contract

Both front ends speak the same payloads. That makes the CLI, the web app and the tests interchangeable.

**Clarify:** `interrupt()` payload:

```json
{"type": "clarify", "round": 1, "max_rounds": 2,
 "questions": ["Which kind of engineer: software, civil, mechanical or electrical?",
               "Should I cover the whole of Texas, or a specific city such as Austin, Dallas, Houston?"],
 "ambiguities": ["…"], "request": {"role": "Engineer", "location": "Texas"}}
```

The web UI turns the options named in each question into one-click chips. Resume with `Command(resume=...)`. Any of these forms works: a list of answers in question order, a `{question: answer}` dict, or a single string for one question.

**Approve plan:** `interrupt()` payload:

```json
{"type": "approve_plan", "plan": {"title_variants": ["…"], "where": "Texas", "country": "us", "max_days_old": 30, "…": "…"},
 "error": null, "message": "Approve the search plan, or edit it, before any API quota is spent."}
```

Resume with `{"action": "approve"}` or `{"action": "edit", "plan": {...fields to change...}}`. An edit that fails validation, or names a country Adzuna doesn't cover, interrupts again with `error` set.

## LLM calls

| Step | Output | Fallback when no key, or all models fail |
|---|---|---|
| intake parse | `HiringRequest` | Rule parser |
| clarity check | `ClarityAssessment` | Rules only |
| merge answers | `HiringRequest` | Option matching |
| plan | `SearchPlan` | Role-family templates |
| gather | tool calls (`bind_tools`) | `ScriptedToolCaller`, which emits real tool calls |
| analyse batch | `ExtractionResult` | Lexicon extractor |
| canonicalise skills | `SkillCanonicalisation` | Alias table and fuzzy merge only |
| write brief | `BriefDraft` | Deterministic template |

`llm.structured()` tries, in order:

1. primary model with JSON-schema output
2. primary model with tool-calling output
3. fallback model with JSON schema
4. fallback model with tool calling
5. the offline function

Each brief's run notes list the model that actually answered.

## Data path for one posting

```
Adzuna result → to_posting() → Posting
   → dedupe (id → title-core + company + city → description hash), earliest copy kept
   → is_relevant(title, variants, excludes)
   → compact() (600-char snippet) → analyse_batch → PostingExtraction (skills, seniority, work mode)
   → aggregate:
        salary.compute_comp  (drop predicted, infer period, annualise, plausibility, trim, P25/P50/P75, FX)
        skills.count_skills  (aliases, fuzzy merge, once per posting)
        demand.*             (recency buckets, top employers, agency flag)
        confidence.*         (rules table)
        outlook.score_outlook
   → MarketStats.facts: {key: Stat(value, display, n, posting_ids, confidence)}
```

The `facts` dict is the contract between code and LLM. The writer gets `STATS` as JSON: one entry per fact with its `key`, `label`, `display` value (e.g. `comp.median_annual`, `$144k`), `n` and `confidence`. Each insight it writes must name a `stat_key`. `assemble` then attaches that fact's evidence count, posting ids and confidence. The LLM never sets those fields.

## Web app

`app/api.py` compiles the graph once with the SQLite checkpointer and store. Each run has a worker thread that calls `graph.stream(..., stream_mode="updates")` and appends events to a buffer. `GET /events?after=N` streams that buffer over SSE, so a reconnecting browser resumes from its last event. When the stream stops at an interrupt, the run is marked `interrupted`. `POST /resume` starts a new worker with `Command(resume=value)` on the same thread id.

If the run isn't in memory (after a server restart), `GET /api/runs/{id}` rebuilds its status from `graph.get_state()`.
