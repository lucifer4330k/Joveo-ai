# Transcript: Data Analyst, Bangalore

- thread_id: `sample-01`
- model: offline-heuristic (no LLM key set)
- data source: Demo job market (synthetic, no Adzuna key set)

- **intake**: role='Data Analyst' location='Bangalore' (city, in)
- **plan_search**: Data Analyst, Business Intelligence Analyst, Reporting Analyst | where=Bangalore | 30 days
- **gather**: search_jobs('Data Analyst', page 1); search_jobs('Business Intelligence Analyst', page 1); search_jobs('Reporting Analyst', page 1)
- **tools**: 'Data Analyst' p1: 50 results; 'Business Intelligence Analyst' p1: 12 results; 'Reporting Analyst' p1: 17 results
- **gather**: search_jobs('Data Analyst', page 2)
- **tools**: 'Data Analyst' p2: 7 results
- **gather**: done: Stopping: no more useful pages (86 postings collected).
- **collect**: 56 relevant after dedupe (30 duplicates removed)
- **analyse_batch**: batch 1: 6 postings ok
- **analyse_batch**: batch 0: 50 postings ok
- **aggregate**: 56 relevant, 19 facts, outlook Favourable
- **write_brief**: draft with 7 insight(s)
- **validate_brief**: all numbers trace to the data
- **finalize**: brief ready: outlook Favourable
