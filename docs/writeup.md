# Talent Market Scout: one-page write-up

## The problem

A recruiter asks "what's the market like for a Data Analyst in Bangalore?" A plain LLM answers confidently from memory, with numbers nobody can check. This agent answers from live job postings. It shows its evidence, and it asks the human when the request is ambiguous rather than guessing.

## Architecture

The agent is a LangGraph `StateGraph` over a typed `ScoutState`, with 13 nodes, 2 interrupts and 5 conditional routers. It moves through four phases:

1. **Understand.** `intake` parses the request into a Pydantic `HiringRequest` and grounds the location against a gazetteer of Adzuna countries, states and cities. A clarity check runs: cheap deterministic rules first (ambiguous job words like "engineer", a state with no city, an unsupported country), then an LLM check only if the rules find nothing. If anything is unclear, the graph **interrupts**.
2. **Plan.** `plan_search` drafts a `SearchPlan`: title variants, location, window and budget. Code guardrails clamp it. A second **interrupt** lets the human approve or edit it before any API quota is spent.
3. **Gather.** A tool-calling loop: the model, bound to the `search_jobs` `@tool`, decides which titles and pages to fetch within a budget of 6 calls. `collect` dedupes at three levels (Adzuna id, title-company-city fingerprint, description hash) and filters for relevance. If fewer than 30 postings are relevant, `broaden` loosens the search, at most twice.
4. **Analyse and write.** `Send` fans the postings out to parallel `analyse_batch` nodes (50 each) for skill, seniority and work-mode extraction. `aggregate` computes all the statistics in plain Python. `write_brief` asks the LLM for prose that cites only keys from a `STATS` table. `validate_brief` checks that every number in the prose exists in `STATS`. If one doesn't, the brief goes back for one rewrite; if it still fails, the bad sentences are dropped.

**The central design decision is that the LLM never does arithmetic.** It decides what to search, reads job descriptions and writes the prose. Medians, shares, counts, confidence levels and the outlook score are computed by code that is unit-tested. That is what makes "every insight carries an evidence count and posting ids" true by construction rather than by hope.

Persistence uses `SqliteSaver` for checkpoints, so a paused run survives a process restart and the web UI can reattach by thread id. A `SqliteStore` keeps per-user preferences (currency, country) across runs.

## Human in the loop

There are two pauses, both implemented as `interrupt()` and resumed with `Command(resume=...)`:

| Pause | When | What the human sees | Guardrails |
|---|---|---|---|
| **Clarify** | The request is ambiguous or incomplete | Up to 3 questions; the UI turns the options they name into one-click chips | 2 rounds at most. After that, stated defaults are used and listed as assumptions. Vague answers ("dunno") trigger one re-ask. |
| **Approve plan** | Before any API call (skippable per run) | The full search plan, editable | Edits are re-validated by Pydantic. An invalid edit re-interrupts with the error and keeps the human's values. |

The same graph drives both front ends. The CLI reads answers from stdin or a scripted `--answers` list. The web app streams node updates over SSE, renders pause cards with one-click answer chips, and posts the answer to `/resume`.

## Failure modes and how they're handled

| Failure | Handling |
|---|---|
| Adzuna 429 / 5xx / timeout | Token-bucket limiter, tenacity retries honouring `Retry-After`, and a 24-hour SQLite cache. After the retries, the error goes back to the model as a tool message so it can try something else. |
| Model returns malformed JSON | Structured output chain: JSON schema, then tool calling, then the fallback model, then a deterministic template. |
| Model invents a number | `validate_brief` catches it, asks for one rewrite, then drops the sentence. |
| One analysis batch fails | Dropped with a warning in the run notes. The brief ships with the rest. |
| Too few postings (niche role) | Two broaden rungs; each assumption is written down; confidence drops a level. |
| Location not covered by Adzuna | A clarifying question first; otherwise an honest "not covered" brief with zero invented figures. |
| Mixed or missing pay data | Predicted salaries excluded; period inferred and the inferred share reported; no band under 5 disclosed salaries. |

## What's next

- **Supply side.** Adzuna shows demand only. A candidate-supply source (LinkedIn Talent Insights, or internal ATS data) would turn the outlook from a proxy into a real ratio.
- **Full descriptions.** Adzuna returns snippets. Fetching full text for a sample would improve skill recall.
- **Trends.** Store each run's stats and show change over time ("demand up 18% vs last month").
- **Scale-out.** Move to the Postgres checkpointer and store and a Redis event bus so the web tier can run more than one instance.
- **Evaluation set.** A labelled set of postings to measure extraction precision and recall, and to track it across prompt or model changes.
- **Live FX** in place of fixed reference rates.
