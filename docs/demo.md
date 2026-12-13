# Demo walkthrough

A 5-minute script that shows every objective. It works with no keys (demo mode). With keys in `.env`, the same steps run on Claude and live Adzuna data.

## 0. Start

```bash
uvicorn app.api:app --port 8000
```

Open <http://localhost:8000>. The badges at the top right say which mode you're in ("Offline reasoning" / "Demo job data" without keys).

## 1. Straight through: "Data Analyst, Bangalore"

1. Type `Data Analyst, Bangalore` and tick **Skip the search-plan review**. Press **Scout the market**.
2. Watch **The agent's route** on the left. Each graph node lights blue as it runs. The field log shows the `search_jobs` tool calls (title, page, results).
3. Note `collect`: some postings are removed as duplicates. Note `analyse_batch`, which runs as parallel branches.
4. The brief appears:
   - the **outlook gauge**;
   - **insights**, each with a confidence chip and a posting count. Open **Show evidence** to see the posting ids behind one;
   - the **pay range bar** (P25–P75 with the median);
   - **skills**, **employers** and **recency** bars;
   - **recommendations**;
   - **run notes**, which list every fetch, the assumptions and the `DEMO DATA` notice.
5. Click **JSON** and **Markdown** to download.

*Shows: StateGraph, tool binding, `Send` batches, structured output, evidence and confidence, JSON and Markdown output.*

## 2. Both pauses: "Engineer, Texas"

1. Untick **Skip the search-plan review**. Type `Engineer, Texas` and press the button.
2. The route stops on **Ask you to clarify** in amber. The pause card asks two questions with answer chips. Pick **software** and **whole state**, then **Send answers**.
3. The route stops again on **You approve the plan**. Change the *country* to `zz` and approve: the graph rejects the edit and shows the error inline, with your values kept.
4. Fix it (e.g. days `45`) and approve. The diff shows what you changed.
5. The run completes with a **Competitive** outlook.

*Shows: `interrupt()` and `Command(resume=...)` for clarify, the second pause for plan approval, and validation of human edits.*

## 3. Persistence

1. Copy the URL. It ends with `#run=web-…`.
2. Stop the server (Ctrl+C) and start it again.
3. Open the URL. The finished run reattaches from `data/checkpoints.sqlite`.

You can also start a run, stop the server while it waits on a pause, restart, and answer the pause. It continues from the checkpoint.

*Shows: the checkpointer.*

## 4. Edge cases (optional, about 1 minute each)

| Type | What to point out |
|---|---|
| `Underwater Welder, Mysore` | Too few postings: the route goes through **Broaden the search** twice, and run notes record each loosening. Confidence drops. |
| `Data Analyst, Dubai` | Unsupported country: a pause asks which supported country to use. Answer `dunno` and you get an honest "not covered" brief with no figures. Answer `Singapore` and it carries on. |
| `Engineer, Texas`, answering `dunno` twice | Vague answers: after 2 rounds it uses stated defaults and lists them as assumptions. |
| `Software Engineer, United States` | Large market: about 180 postings, analysed in 4 parallel batches. The Adzuna total is reported separately from the sample analysed. |

## 5. Memory (Store)

Run `Data Analyst, London, pay in EUR`, then `Data Analyst, Manchester`, with the same browser. The user id is kept in localStorage. The second brief's assumptions say *"Applied your remembered preference: pay shown in EUR."*

*Shows: the stretch goal, a Store that remembers preferences.*

## CLI version

The same flow runs in a terminal:

```bash
scout "Engineer, Texas"                      # answer the questions, press Enter to approve
scout --graph                                # print the graph as Mermaid
```
