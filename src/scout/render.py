"""MarketBrief -> Markdown. Rendered by code from the JSON, so the two never disagree."""
from __future__ import annotations

from .analysis.salary import fmt_money
from .schemas import MarketBrief

_BADGE = {"High": "🟢 High", "Medium": "🟡 Medium", "Low": "⚪ Low"}
def _t(text: object) -> str:
    """Neutralise HTML and line breaks in model- or posting-derived text, so a lax Markdown viewer can't run it."""
    return " ".join(str(text).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").split())


_OUTLOOK = {"Favourable": "🟢 Favourable", "Competitive": "🟠 Competitive", "Hard to fill": "🔴 Hard to fill"}


def render_markdown(b: MarketBrief) -> str:
    r, o, n = b.recommendations, b.hiring_outlook, b.run_notes
    lines = [
        f"# Talent Market Brief: {_t(b.role)}, {_t(b.location)}",
        "",
        f"> {_t(b.summary)}",
        "",
        f"**Hiring outlook: {_OUTLOOK.get(o.rating.value, o.rating.value)}** (score {o.score}/6, {o.confidence.value} confidence)  ",
        f"{_t(o.reason)}",
        "",
        "## Insights",
        "",
        "| # | Dimension | Finding | Confidence | Postings |",
        "|---|-----------|---------|------------|----------|",
    ]
    for i, ins in enumerate(b.insights, 1):
        lines.append(f"| {i} | {ins.dimension.title()} | {_t(ins.finding).replace('|', '/')} | "
                     f"{_BADGE.get(ins.confidence.value, ins.confidence.value)} | {ins.evidence_count} |")
    lines += ["", "## Recommendations", "", f"- **Job title:** {_t(r.job_title)}"]
    if r.salary_band:
        s = r.salary_band
        lines.append(f"- **Salary band ({s.currency}, per {s.period}):** {fmt_money(s.low, s.currency)} to "
                     f"{fmt_money(s.high, s.currency)}, median {fmt_money(s.median, s.currency)} "
                     f"(middle 50% of {s.n_disclosed} disclosed salaries)")
    else:
        lines.append("- **Salary band:** not reported: too few postings disclose pay for a reliable range")
    if r.lead_skills:
        lines.append(f"- **Lead the job description with:** {_t(', '.join(r.lead_skills))}")
    lines += [
        "", "## Run notes", "",
        f"- **Data source:** {n.data_source}",
        f"- **Model:** {n.model}",
        f"- **Fetch attempts:** {n.fetch_attempts} · **fetched:** {n.postings_fetched} · "
        f"**after dedupe:** {n.postings_after_dedupe} · **analysed:** {n.postings_analysed}",
        f"- **Generated:** {n.generated_at:%Y-%m-%d %H:%M}",
    ]
    if n.questions_and_answers:
        lines += ["", "### Questions asked", ""]
        lines += [f"- **Q:** {_t(qa.question)}  \n  **A:** {_t(qa.answer)}" for qa in n.questions_and_answers]
    if n.search_queries:
        lines += ["", "### Search queries", ""] + [f"- `{_t(q).replace('`', '')}`" for q in n.search_queries]
    if n.assumptions:
        lines += ["", "### Assumptions", ""] + [f"- {_t(a)}" for a in n.assumptions]
    if n.warnings:
        lines += ["", "### Warnings", ""] + [f"- {_t(w)}" for w in n.warnings]
    lines += ["", "<details><summary>Evidence: sample posting IDs per insight</summary>", ""]
    lines += [f"- `{ins.stat_key}`: {_t(', '.join(ins.sample_posting_ids)) or 'n/a'}" for ins in b.insights]
    lines += ["", "</details>", ""]
    return "\n".join(lines)
