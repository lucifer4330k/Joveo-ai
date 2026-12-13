# Samples

The two runs the brief asks for. Each folder holds:

| File | What it is |
|---|---|
| `brief.json` | The `MarketBrief`, schema-validated |
| `brief.md` | The same brief rendered as Markdown |
| `transcript.md` | Every node update in order, plus each pause with its questions and the answers given (the Q&A) |

| Sample | Request | Path through the graph |
|---|---|---|
| [01_data_analyst_bangalore](01_data_analyst_bangalore/) | `Data Analyst, Bangalore` | Clear request, so there is no clarify pause. Run with `--auto-approve`, so it goes straight through. 4 tool calls → 86 postings → 56 relevant → 2 parallel batches → **Favourable**. |
| [02_engineer_texas](02_engineer_texas/) | `Engineer, Texas` | **Clarify pause** with two questions (which engineer? whole state or a city?), answered `software` and `whole state`. Then the **plan-approval pause**, answered `approve`. 5 tool calls → 167 postings → 140 relevant → 3 parallel batches → **Competitive**. |

## These were produced in demo mode

No API keys were set when these were generated, so:

- reasoning used the offline heuristics (`model: offline-heuristic` in each transcript), and
- postings came from the built-in **synthetic** job market. Each brief carries a `DEMO DATA` note.

The graph, pauses, tool calls, dedupe, statistics, confidence rules and validation are the same code that runs with real keys. **The market figures themselves are illustrative, not real.**

## Regenerate

```bash
scout "Data Analyst, Bangalore" --offline --auto-approve --thread sample-01 --out samples/01_data_analyst_bangalore
scout "Engineer, Texas" --offline --thread sample-02 --answers '["software", "whole state", "approve"]' --out samples/02_engineer_texas
```

Demo mode is deterministic: the same command gives the same brief. Drop `--offline` and set the keys in `.env` to produce live versions.
