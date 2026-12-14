# Talent Market Scout

A human-in-the-loop LangGraph agent. You give it a hiring request ("Data Analyst, Bangalore"). It returns a **talent market brief**: demand, pay, skills, top employers and a hiring outlook. Every number in the brief traces back to real job postings.

It asks before it guesses. A vague request ("Engineer, Texas") pauses the graph with a clarifying question. Before it spends API calls, it pauses again so you can approve or edit the search plan.

```
"Engineer, Texas"
   │
   ├─ ⏸  Which kind of engineer: software, civil, mechanical or electrical?   → software
   ├─ ⏸  Whole of Texas, or a city such as Austin, Dallas, Houston?            → whole state
   ├─ ⏸  Search plan: 4 titles, Texas, last 30 days. Approve or edit?          → approve
   │
   ├─ 5 tool calls to the Adzuna jobs API → 167 postings → 140 relevant after dedupe
   ├─ 3 parallel analysis batches (LangGraph Send)
   ├─ statistics computed in code, prose written by the LLM, every number re-checked
   │
   └─ Brief: Competitive outlook · median $144k (IQR $117k – $158k) · lead with Git, PostgreSQL, Python
```

**The design rule: the LLM writes the words, code computes the numbers.** Counts, medians, shares and the outlook score are computed in Python. The LLM gets them as a numbered `STATS` table and may only cite them. A validation loop rejects any number in the prose that is not in `STATS` and asks for a rewrite.

---

## Contents

- [Quick start (2 minutes, no keys)](#quick-start-2-minutes-no-keys)
- [Using real data](#using-real-data)
- [Command line](#command-line)
- [Web app](#web-app)
- [How it works](#how-it-works)
- [What's in a brief](#whats-in-a-brief)
- [Edge cases](#edge-cases)
- [Configuration](#configuration)
- [Tests](#tests)
- [Deploying](#deploying)
- [Project layout](#project-layout)
- [Known limitations](#known-limitations)

**Plain-language write-up (PDF, with diagrams and screenshots): [docs/Talent-Market-Scout-Writeup.pdf](docs/Talent-Market-Scout-Writeup.pdf).** It covers architecture, human-in-the-loop, failure modes and what's next.

Also see [docs/writeup.md](docs/writeup.md) (one-page technical write-up), [docs/architecture.md](docs/architecture.md) (graph, state and routers in depth), [docs/demo.md](docs/demo.md) (demo walkthrough) and [samples/](samples/).

---

## Quick start (2 minutes, no keys)

You need Python 3.11 or later. [uv](https://docs.astral.sh/uv/) is recommended; plain pip works too.

```bash
git clone <this repo> talent-market-scout
cd talent-market-scout

# with uv
uv venv --python 3.11
uv pip install -e ".[dev]"

# or with pip
python -m venv .venv
# Windows: .venv\Scripts\activate    macOS/Linux: source .venv/bin/activate
pip install -e ".[dev]"
```

Run it:

```bash
scout "Data Analyst, Bangalore" --auto-approve      # straight through, no pauses
scout "Engineer, Texas"                             # answers 2 questions, then approve the plan
uvicorn app.api:app --port 8000                     # web app at http://localhost:8000
```

With no keys set, the project runs in **demo mode**:

- Every LLM call is replaced by a deterministic heuristic. Tool calls are still real LangChain tool calls, emitted by a scripted chat model.
- Postings come from a built-in **synthetic** Adzuna-shaped market. It includes syndicated duplicates, missing salaries, hourly and monthly pay, and Adzuna's "predicted" salaries.
- Every brief says `DEMO DATA` in its run notes, and the UI shows a "Demo job data" badge. **Demo figures are illustrative, not real market data.**

Demo mode exercises the same graph, interrupts, checkpointer, routers, `Send` batches and validation loop as live mode.

## Using real data

Copy `.env.example` to `.env` and fill in what you have. The two halves are independent: real jobs with offline reasoning works, and so does the reverse.

| Key | Where to get it | What it turns on |
|---|---|---|
| `ANTHROPIC_API_KEY` | [console.anthropic.com](https://console.anthropic.com/) | Claude for parsing, clarifying, planning, tool calling, skill extraction and writing |
| `ADZUNA_APP_ID`, `ADZUNA_APP_KEY` | [developer.adzuna.com](https://developer.adzuna.com/) (free) | Live postings from the Adzuna search API |
| *(none needed)* | [frankfurter.dev](https://frankfurter.dev) (free, keyless) | Live exchange rates when pay is shown in another currency; on by default, off with `SCOUT_OFFLINE=1` |

`.env` is git-ignored. Never commit keys. The default models are `anthropic:claude-sonnet-5-5` (primary) and `anthropic:claude-haiku-5-5` (fallback). Change them with `SCOUT_MODEL` and `SCOUT_FALLBACK_MODEL`.

Adzuna covers these countries: `gb us at au be br ca ch de es fr in it mx nl nz pl sg za`. A request elsewhere (for example "Dubai") gets an honest "not covered" brief instead of invented numbers.

## Command line

```
scout [REQUEST] [--auto-approve] [--thread ID] [--user ID] [--out DIR]
                [--answers JSON] [--offline] [--memory] [--graph]
```

| Flag | Meaning |
|---|---|
| `REQUEST` | Free text such as `"Senior Python developer in Austin, remote ok"`. Prompted for if omitted. |
| `--auto-approve` | Skip the plan-approval pause. The clarify pause still happens when the request is vague. |
| `--thread ID` | Checkpoint thread id. Runs persist in `data/checkpoints.sqlite`. |
| `--user ID` | User id for remembered preferences (default `cli-user`). |
| `--out DIR` | Write `brief.json`, `brief.md` and `transcript.md` to `DIR`. |
| `--answers JSON` | Scripted answers for the pauses, as a flat list in order: one item per clarifying question, then `"approve"` (or an edited plan object) for the plan. Useful for demos and CI. |
| `--offline` | Force demo mode even if keys are set. |
| `--memory` | In-memory checkpointer and store; nothing is written to disk. |
| `--graph` | Print the compiled graph as Mermaid and exit. |

At the plan pause, press Enter to approve, or paste a JSON object with the fields to change, for example `{"max_days_old": 45, "title_variants": ["Data Analyst", "BI Analyst"]}`. Editable fields: `title_variants`, `broader_titles`, `where`, `country`, `distance_km`, `max_days_old`, `target_postings`, `min_relevant`, `exclude_terms`. Invalid edits are rejected and the pause is shown again.

Example of a fully scripted run:

```bash
scout "Engineer, Texas" --answers '["software", "whole state", "approve"]' --out out/texas
```

## Web app

```bash
uvicorn app.api:app --port 8000        # or: python -m app.api  (reads HOST / PORT)
```

Open <http://localhost:8000>. What you see:

- **The agent's route:** the 13 graph nodes, lit live as the run streams over Server-Sent Events. Blue means running or done; amber means waiting for you.
- **Pause cards:** clarifying questions with one-click answer chips, and a plan editor that shows your edits as a diff. Invalid edits (for example country `zz`) are rejected by the graph itself and shown inline, with your values kept.
- **Field log:** each tool call with its query, page and result count.
- **The brief:** outlook gauge, insights with confidence chips and expandable evidence (posting ids), the pay range bar, skill, employer and recency bars, recommendations, run notes, and JSON or Markdown download.
- **Deep links:** `/#run=<thread id>` reattaches to any run. It survives a server restart because state lives in the SQLite checkpointer.

The page respects `prefers-reduced-motion` and works down to phone width.

| Endpoint | Purpose |
|---|---|
| `POST /api/runs` `{request, user_id?, auto_approve?}` | Start a run; returns `{thread_id}` |
| `GET /api/runs/{id}/events?after=N` | SSE stream of node updates, interrupts and the final brief |
| `POST /api/runs/{id}/resume` `{value}` | Answer a pause (`409` if the run is not paused) |
| `GET /api/runs/{id}` | Current snapshot (status, pending interrupt, brief) |
| `GET /api/runs/{id}/brief.json`, `/brief.md` | Downloads |
| `GET /api/meta`, `/api/health` | Mode badges, liveness |

## How it works

```mermaid
graph TD
    START([start]) --> intake
    intake -. vague .-> clarify
    clarify --> intake
    intake -. clear .-> plan_search
    plan_search -. needs review .-> approve_plan
    plan_search -. auto-approve .-> gather
    approve_plan --> gather
    gather -. tool calls .-> tools
    tools --> gather
    gather -. done / budget .-> collect
    collect -. too few, retries left .-> broaden
    broaden --> gather
    collect -. Send x N .-> analyse_batch
    collect -. nothing to analyse .-> aggregate
    analyse_batch --> aggregate
    aggregate --> write_brief
    write_brief --> validate_brief
    validate_brief -. numbers don't trace .-> write_brief
    validate_brief -. ok .-> finalize
    finalize --> END([end])
```

| Node | Kind | Does |
|---|---|---|
| `intake` | LLM + rules | Parse the request into a typed `HiringRequest`, ground the location, apply remembered preferences, and decide if it's clear |
| `clarify` | **interrupt** | Ask up to 3 questions, at most 2 rounds; then fall back to stated defaults |
| `plan_search` | LLM + guardrails | Build a `SearchPlan`: title variants, `where`, days, page budget |
| `approve_plan` | **interrupt** | Approve or edit; edits are re-validated and re-asked on error |
| `gather` | LLM with `bind_tools` | Decide which `search_jobs` calls to make (budget: 6) |
| `tools` | `ToolNode` | Call Adzuna with rate limiting, retries and a cache; errors become messages |
| `collect` | code | Three-level dedupe, relevance filter, market count |
| `broaden` | code | Strip seniority, add broader titles, widen location and window (max 2 retries) |
| `analyse_batch` | LLM, **parallel via `Send`** | Extract skills, seniority and work mode per batch of 50 |
| `aggregate` | code | Pay stats, skill counts, employers, recency, confidence and outlook score |
| `write_brief` | LLM, structured output | Prose that cites `STATS` keys |
| `validate_brief` | code | Every number traces? 2–3 sentence summary? All dimensions covered? |
| `finalize` | code | Assemble the `MarketBrief`, render Markdown, save preferences to the Store |

How each assessment requirement is met:

| Requirement | Where |
|---|---|
| `StateGraph` with typed state | `ScoutState` (`TypedDict` with reducers) in [src/scout/state.py](src/scout/state.py); graph in [src/scout/graph.py](src/scout/graph.py) |
| `interrupt()` clarify, resumed with `Command(resume=...)` | [src/scout/nodes/intake.py](src/scout/nodes/intake.py) `clarify`; resumed by the CLI and `POST /resume` |
| Checkpointer | `SqliteSaver` (`data/checkpoints.sqlite`); `InMemorySaver` in tests |
| Conditional edge: clarify or skip | `route_after_intake` |
| Conditional edge: enough postings or fetch again (max 2) | `route_enough` → `broaden` |
| Jobs API as a `@tool`, bound to the model | `search_jobs` in [src/scout/tools/adzuna.py](src/scout/tools/adzuna.py); `bind_tools` in [src/scout/llm.py](src/scout/llm.py) |
| Pydantic structured output | [src/scout/schemas.py](src/scout/schemas.py); `with_structured_output` in `llm.structured` |
| Web UI that handles the pause | [app/](app/) |
| Second pause for plan approval | `approve_plan` |
| `Send`-based parallel batches | `route_enough` returns `[Send("analyse_batch", ...)]` |
| Retry and fallback models | JSON schema, then tool calling, then fallback model; `with_fallbacks` for tool calling; tenacity for HTTP |
| Store for preferences (stretch) | `SqliteStore`, namespace `("users", user_id)`: currency and country are reused on the next run (noted as an assumption); the last auto-approve choice is recorded |
| JSON + Markdown brief | `MarketBrief` and [src/scout/render.py](src/scout/render.py) |
| Samples | [samples/](samples/) |

## What's in a brief

`MarketBrief` (JSON, and the same content as Markdown):

- **summary:** 2–3 sentences (checked by the validator).
- **insights (3–8):** each has a dimension (demand, compensation, skills), the finding, a **confidence** tag, an **evidence count** and up to 10 sample posting ids.
- **recommendations:** job title (the most common real title), salary band (P25–P75 of disclosed pay, only when at least 5 salaries are disclosed), and 3–6 lead skills. Soft skills such as "Communication" are counted but never recommended as a lead.
- **hiring_outlook:** `Favourable`, `Competitive` or `Hard to fill`, with a reason, a score out of 6 and a confidence.
- **run_notes:** data source, models used, postings fetched, deduped and analysed, every fetch call, warnings, and every assumption made on your behalf.

### Confidence rules

Confidence is set by code, never by the LLM:

| Insight | High | Medium | Low |
|---|---|---|---|
| Demand / disclosure | ≥ 30 relevant postings | 10–29 | < 10 |
| Top employer | ≥ 30 postings and top employer ≥ 3 | 10–29 | < 10 |
| Salary range | ≥ 20 disclosed and IQR/median ≤ 0.6 | 8–19 disclosed, or wider | < 8 disclosed, or > 30% of periods inferred |
| Skill frequency | ≥ 30 analysed and share ≥ 20% | 10–29 analysed, or 10–20% | < 10 analysed, or < 10% |

Data from a broadened search drops one level.

### Hiring outlook score

| Signal | 0 | 1 | 2 |
|---|---|---|---|
| Demand: relevant postings in the last 30 days | < 20 | 20–100 | > 100 |
| Competition: distinct employers | < 10 | 10–40 | > 40 |
| Scarcity: senior/lead share, or niche (< 50 ads on Adzuna) | < 25% | 25–50% | > 50% or niche |

A score of 0–2 is Favourable, 3–4 Competitive and 5–6 Hard to fill. Adzuna shows open jobs, not candidates, so this is a **demand-side proxy**. Every brief says so.

### Pay handling

- Adzuna's `salary_is_predicted` values are excluded.
- The pay period (hourly, daily, monthly, annual, or Indian "LPA") is read from the text where stated, otherwise inferred from magnitude; the inferred share is reported.
- Values are annualised and filtered by plausibility.
- The top and bottom 2.5% are trimmed when n ≥ 40.
- When pay must be shown in another currency, it is converted with **live European Central Bank rates** from [Frankfurter](https://frankfurter.dev) (free, no key, cached for 12 hours). If that service can't be reached, the dated static rates in [salary.py](src/scout/analysis/salary.py) are used. The brief says which rates were used and their date.

## Edge cases

| Case | Behaviour |
|---|---|
| **More than 200 postings** | Fetch stops at the target (150) or the tool budget (6 calls). Analysis runs in parallel batches of 50. The market total from Adzuna is reported separately from the sample analysed. |
| **Niche role** ("Underwater Welder, Mysore") | Fewer than 30 relevant postings → `broaden`: rung 1 adds broader titles and 60 days; rung 2 widens the location and goes to 90 days. Every step is written to run notes, and confidence drops one level. |
| **Vague request** ("Engineer, Texas") | Rule checks run first (ambiguous role, state vs city, missing location), then an LLM clarity check. Questions come with answer options. |
| **Vague answers** ("dunno", "whatever") | Asked once more. After 2 rounds, stated defaults are used (e.g. Software Engineer, whole state) and listed as assumptions. |
| **Unsupported country** ("Data Analyst, Dubai") | Asked which supported country to use. If none, the brief says the location isn't covered. No numbers are invented. |
| **Missing salaries** | No band below 5 disclosed salaries; the disclosure share is reported instead. |
| **Mixed salary formats** | See [Pay handling](#pay-handling). |
| **Rate limits / API errors** | Token-bucket limiter, tenacity retries on 429/5xx/timeouts (honouring `Retry-After`), 24-hour SQLite cache. A failed tool call becomes an `ERROR:` tool message, so the model can adapt. A failed batch is dropped with a warning; the brief still ships. |
| **LLM failure** | JSON schema, then tool calling, then fallback model. If all fail, the deterministic template writes the brief. |
| **Invalid plan edit** | Pydantic validation, then re-interrupt with the error message. |

## Configuration

Tunables live in [src/scout/config.py](src/scout/config.py):

| Constant | Default | Meaning |
|---|---|---|
| `MAX_CLARIFY_ROUNDS` | 2 | Clarify pauses before defaults are used |
| `MAX_FETCH_RETRIES` | 2 | Broaden rungs |
| `TOOL_CALL_BUDGET` | 6 | `search_jobs` calls per attempt |
| `TARGET_POSTINGS` | 150 | Stop fetching after this many |
| `MIN_RELEVANT` | 30 | Below this, broaden |
| `BATCH_SIZE` | 50 | Postings per parallel analysis batch |
| `MIN_SALARIES_FOR_BAND` | 5 | Disclosed salaries needed for a band |
| `DEFAULT_MAX_DAYS_OLD` | 30 | Posting window |

Environment variables are listed in [.env.example](.env.example).

## Tests

```bash
pytest -q
```

There are 56 tests. They run offline (`SCOUT_OFFLINE=1` is set in `conftest.py`) in a few seconds:

- **Analysis:** pay-period inference, annualising, percentiles, three-level dedupe, skill aliases and fuzzy merge, confidence, outlook.
- **Routing:** each router branch, including the broaden cap and `Send` fan-out.
- **HITL:** clarify, then resume; vague answers twice, then defaults; plan edit invalid, then valid; niche role broadens twice; unsupported country; Store remembers currency across runs.
- **Failures:** API down, 429 retries, timeouts, rate limiter, malformed LLM output, fallback model, a failed batch, and the validator catching invented numbers.
- **Security:** Basic auth, headers, run-id and input validation, body cap, concurrency and hourly limits, resume races, leak-free errors, tool-argument clamping, alias poisoning, Markdown escaping.

## Deploying

The web app is a single container: one process, SQLite state on a volume. Deploy it as **one instance with a persistent disk**.

### Recommended host: Render

[render.yaml](render.yaml) is a ready Blueprint: Docker runtime, health check, 1 GB disk at `/data`, one instance.

1. Push the repo to GitHub (`.env` and `data/` are git-ignored).
2. In Render: **New → Blueprint**, then pick the repo.
3. Fill the secrets it asks for: `SCOUT_BASIC_AUTH` (`user:long-random-password`), `ANTHROPIC_API_KEY`, `ADZUNA_APP_ID`, `ADZUNA_APP_KEY`.
4. Open the URL; the browser asks for the user and password.

Render terminates HTTPS and forwards to the container on `$PORT`. A persistent disk needs the Starter plan (about $7 a month).

Alternatives that fit the same image:

| Host | Notes |
|---|---|
| **Fly.io** | `fly launch` from the Dockerfile, `fly volumes create scout_data --size 1`, mount it at `/data`, `fly secrets set ...`, and keep 1 machine. |
| **Railway** | Deploy from the Dockerfile and add a volume at `/data`. Set the variables in the dashboard. |
| **A small VM** (Lightsail, Hetzner, a DigitalOcean droplet) | `docker run` behind Caddy or nginx for HTTPS. Set `FORWARDED_ALLOW_IPS` to the proxy's IP. |

Hosts that are not a fit: **Vercel, Netlify and Lambda-style serverless.** Runs take 30–90 s, hold an SSE connection open and pause for human input. Serverless also has no persistent disk for the checkpointer.

### Local container

```bash
docker build -t talent-market-scout .
docker run -p 8000:8000 --env-file .env -v scout-data:/data talent-market-scout
```

### Security model

| Guard | Setting | Default |
|---|---|---|
| HTTP Basic auth on every route except `/api/health` | `SCOUT_BASIC_AUTH=user:password` | off (a warning is logged at startup) |
| Concurrent runs | `SCOUT_MAX_ACTIVE_RUNS` | 3 (`503` + `Retry-After` beyond) |
| New runs per hour, whole server | `SCOUT_RUNS_PER_HOUR` | 30 (`429` beyond); caps API spend |
| Request body size | fixed | 32 KB (`413`) |
| API docs (`/docs`, `/openapi.json`) | `SCOUT_ENABLE_DOCS=1` | off |

Always on:

- Run ids are 128-bit random (`web-<32 hex>`) and validated on every route. Knowing the id is what grants access to a run, so share run links like passwords.
- Security headers on every response: a strict CSP with no inline scripts, `nosniff`, `frame-ancestors 'none'`, `no-referrer` and HSTS.
- Server errors reach the browser as a generic message. Details go to the server log only. Adzuna credentials are redacted from tool errors.
- Tool arguments chosen by the model are clamped before they reach the Adzuna URL: page ≤ 10, 1–365 days, query ≤ 100 characters.
- Job-posting text is untrusted input to the LLM. It can only influence extraction fields, which are schema-checked. Skill aliases the LLM proposes are filtered to plain names and never override the curated table. All text is rendered with `textContent` in the UI and HTML-escaped in the Markdown download.
- Every graph run has a recursion limit (150 supersteps) on top of the per-loop caps.
- Dependencies are pinned in [requirements.lock](requirements.lock). Audit them with `uvx pip-audit -r requirements.lock`.

Operational notes:

- **Run exactly one instance and one worker.** Live-run buffers, the run budget and locks are in memory, and SQLite has a single writer. Scaling out needs the Postgres checkpointer and store plus a shared event bus.
- **Restarts.** A run that is paused for input survives a restart and can be answered afterwards. A run that is mid-step when the process stops shows as failed; start it again.
- **Rotate a leaked key** at its provider, then update the secret on the host. Keys live only in the host's secret store, never in the image or the repo.
- **Disk growth.** `checkpoints.sqlite` keeps every run. To prune, delete the file during a quiet moment; old run links will then 404.

## Project layout

```
src/scout/
  graph.py            StateGraph, routers, checkpointer and store factories
  state.py            ScoutState (TypedDict + reducers)
  schemas.py          every Pydantic model (request, plan, posting, stats, brief)
  llm.py              structured() with the fallback chain; tool_model()
  offline.py          demo-mode heuristics and the scripted tool-calling model
  knowledge.py        countries, states, cities, role families, skill vocab
  render.py           MarketBrief to Markdown
  cli.py              the `scout` command
  nodes/              intake, plan, gather, analyse, brief
  tools/              adzuna.py (@tool, client, limiter, cache), demo_market.py
  analysis/           salary, dedupe, skills, demand, confidence, outlook
  prompts/            one Markdown prompt per LLM step
app/
  api.py              FastAPI + SSE, drives the graph in a worker thread
  static/             index.html, styles.css, app.js (no build step)
tests/                56 offline tests
samples/              the two required sample runs
docs/                 write-up, architecture, demo walkthrough
```

## Known limitations

- **Demand, not supply.** Adzuna lists jobs, not candidates. The outlook is a proxy built from demand signals, and the brief says so.
- **Adzuna countries only.** There is no UAE, Japan, etc. These get an honest "not covered" brief.
- **Daily FX rates.** Currency conversion uses ECB reference rates, published once per working day, not intraday market rates.
- **Description snippets.** Adzuna returns a truncated description, so skill extraction sees roughly the first 500 characters. Skills listed only further down are missed.
- **Dedupe is heuristic.** It matches on title core, company and city, plus a description hash. Reposts with rewritten text can slip through, and two genuinely different roles with identical titles at one office can be merged.
- **Single process.** The web app keeps live-run buffers in memory and uses SQLite. Scaling out needs Postgres for the checkpointer and store, and a shared event bus.
- **Demo mode is synthetic.** It shows the pipeline, not the market. `DEMO DATA` is printed on every such brief.
- **Live mode is not covered by CI.** Tests run offline. The live Claude and Adzuna paths share the same code and schemas, but they need keys to exercise.
