"""Nodes 11-13: write_brief (LLM writes words), validate_brief (code checks
every number), finalize (run notes, Markdown, long-term memory)."""
from __future__ import annotations

import json
import re
from datetime import datetime
from typing import Any, Optional

from langchain_core.runnables import RunnableConfig
from langgraph.store.base import BaseStore

from .. import offline
from ..config import data_source_label, jobs_are_live
from ..knowledge import ADZUNA_COUNTRIES, SOFT_SKILLS
from ..llm import OFFLINE, load_prompt, structured
from ..render import render_markdown
from ..schemas import (
    BriefDraft, Confidence, HiringOutlook, Insight, MarketBrief, MarketStats, Outlook, Recommendations, RunNotes,
    SalaryBand, UserPrefs,
)
from ..state import ScoutState
from .intake import PREFS_NS, user_id_of

_NUM = re.compile(r"\d+(?:[.,]\d+)*")
_ALWAYS_OK = {7.0, 25.0, 30.0, 50.0, 60.0, 75.0, 90.0, 100.0}


def _location_label(state: ScoutState) -> str:
    req = state["request"]
    country = ADZUNA_COUNTRIES.get(req.country_code or "", ("",))[0]
    loc = req.location or country or "unknown location"
    return f"{loc}, {country}" if country and country.lower() not in loc.lower() else loc


def _dimension_of(key: str) -> str:
    return "compensation" if key.startswith("comp") else "skills" if key.startswith("skills") else "demand"


def assemble(draft: BriefDraft, state: ScoutState, model: str) -> MarketBrief:
    """Code attaches evidence, confidence, salary band and outlook to the LLM's words."""
    stats: MarketStats = state["stats"]
    req = state["request"]
    facts = stats.facts
    insights: list[Insight] = []
    for d in draft.insights[:8]:
        fact = facts.get(d.stat_key)
        insights.append(Insight(
            dimension=fact.dimension if fact else _dimension_of(d.stat_key), finding=d.finding.strip()[:240],
            stat_key=d.stat_key, confidence=Confidence(fact.confidence) if fact else Confidence.LOW,
            evidence_count=fact.n if fact else 0, sample_posting_ids=(fact.posting_ids if fact else [])[:10]))
    if len(insights) < 3:  # pad from the deterministic writer so the schema always holds
        template = _template(state)
        have = {i.stat_key for i in insights}
        for d in template.insights:
            if len(insights) >= 3:
                break
            if d.stat_key not in have and d.stat_key in facts:
                f = facts[d.stat_key]
                insights.append(Insight(dimension=f.dimension, finding=d.finding[:240], stat_key=d.stat_key,
                                        confidence=Confidence(f.confidence), evidence_count=f.n,
                                        sample_posting_ids=f.posting_ids[:10]))
    skill_names = {s.name.lower(): s.name for s in stats.skills}
    lead = [skill_names[s.lower()] for s in draft.lead_skills if s.lower() in skill_names]
    for s in stats.skills:
        if len(lead) >= 3:
            break
        if s.name not in lead and s.name not in SOFT_SKILLS:
            lead.append(s.name)
    comp = stats.comp
    band = None
    if comp and comp.median is not None:
        band = SalaryBand(currency=comp.currency, period="year", low=comp.p25, median=comp.median, high=comp.p75,
                          n_disclosed=comp.n_disclosed)
    o = stats.outlook
    agree = len({o.demand_points, o.competition_points, o.scarcity_points}) == 1
    o_conf = ("High" if agree and stats.n_relevant >= 30 and not stats.broadened
              else "Low" if stats.n_relevant < 10 or stats.broadened else "Medium")
    title = draft.recommended_title.strip() or (stats.top_titles[0][0] if stats.top_titles else req.role or "")
    return MarketBrief(
        role=req.role or "Unknown role", location=_location_label(state), summary=draft.summary.strip(),
        insights=insights[:8],
        recommendations=Recommendations(job_title=title[:80], salary_band=band, lead_skills=lead[:6]),
        hiring_outlook=HiringOutlook(rating=Outlook(o.rating), reason=(draft.outlook_reason.strip() or o.rating)[:160],
                                     score=o.total, confidence=Confidence(o_conf)),
        run_notes=build_run_notes(state, model, []),
    )


def _template(state: ScoutState) -> BriefDraft:
    stats: MarketStats = state["stats"]
    req = state["request"]
    return offline.write_brief({k: v.model_dump() for k, v in stats.facts.items()}, req.role or "", _location_label(state),
                               stats.outlook.model_dump(), stats.top_titles, [s.name for s in stats.skills])


def write_brief(state: ScoutState) -> dict[str, Any]:
    stats: MarketStats = state["stats"]
    req = state["request"]
    attempts = state.get("brief_attempts", 0) + 1
    errors = state.get("brief_errors") or []
    o = stats.outlook
    facts_view = [{"key": f.key, "dimension": f.dimension, "label": f.label, "display": f.display, "n": f.n,
                   "confidence": f.confidence, **({"note": f.note} if f.note else {})} for f in stats.facts.values()]
    user = (f"ROLE: {req.role}\nLOCATION: {_location_label(state)}\n"
            f"OUTLOOK: {o.rating} (score {o.total}/6: demand {o.demand_points}/2, employer competition "
            f"{o.competition_points}/2, profile scarcity {o.scarcity_points}/2; signals {json.dumps(o.signals)})\n"
            f"TOP_TITLES: {json.dumps(stats.top_titles)}\nSKILLS: {json.dumps([s.name for s in stats.skills[:12]])}\n"
            f"STATS:\n{json.dumps(facts_view, ensure_ascii=False, indent=1)}")
    if errors:
        user += "\n\nYOUR PREVIOUS DRAFT FAILED VALIDATION. Fix every issue:\n- " + "\n- ".join(errors)
    warnings = []
    try:
        draft, model = structured(BriefDraft, load_prompt("brief"), user, lambda: _template(state))
    except RuntimeError as exc:
        draft, model = _template(state), OFFLINE
        warnings.append(f"Brief writer LLM failed ({exc.__class__.__name__}); used the template writer.")
    brief = assemble(draft, state, model)
    return {"brief": brief, "brief_attempts": attempts, "warnings": warnings, "models_used": [model]}


def _allowed_numbers(stats: MarketStats, state: ScoutState) -> set[float]:
    allowed = set(_ALWAYS_OK) | {float(i) for i in range(0, 11)}
    plan = state.get("search_plan")
    if plan:
        allowed |= {float(plan.max_days_old), float(plan.target_postings)}
    for f in stats.facts.values():
        for text in (f.display, str(f.value), str(f.n)):
            allowed |= {float(x.replace(",", "")) for x in _NUM.findall(text)}
        if isinstance(f.value, (int, float)):
            v = float(f.value)
            allowed |= {v, round(v), round(v, 1), round(v * 100), round(v * 100, 1)}
    if stats.comp and stats.comp.median:
        for v in (stats.comp.p25, stats.comp.median, stats.comp.p75):
            if v:
                allowed |= {v, round(v / 1000), round(v / 1000, 1), round(v / 100_000, 1), round(v / 100_000, 2)}
    allowed |= {float(x.replace(",", "")) for t, c in stats.top_titles for x in _NUM.findall(f"{t} {c}")}
    allowed |= {float(stats.n_analysed), float(stats.n_relevant), float(stats.n_employers)}
    return allowed


def _bad_numbers(text: str, allowed: set[float]) -> list[str]:
    bad = []
    for raw in _NUM.findall(text):
        try:
            x = float(raw.replace(",", ""))
        except ValueError:
            continue
        if not any(abs(x - a) <= max(0.051, abs(a) * 0.005) for a in allowed):
            bad.append(raw)
    return bad


def sentence_count(text: str) -> int:
    return len([s for s in re.split(r"(?<=[.!?])\s+(?=[A-Z₹$£€])", text.strip()) if s.strip()])


def check_brief(brief: MarketBrief, stats: MarketStats, state: ScoutState) -> list[tuple[str, str]]:
    """Return (target, message) pairs; target is 'summary', 'coverage' or an insight index."""
    problems: list[tuple[str, str]] = []
    allowed = _allowed_numbers(stats, state)
    for i, ins in enumerate(brief.insights):
        if ins.stat_key not in stats.facts:
            problems.append((str(i), f"insight {i + 1}: stat_key '{ins.stat_key}' is not in STATS"))
            continue
        bad = _bad_numbers(ins.finding, allowed)
        if bad:
            problems.append((str(i), f"insight {i + 1} ({ins.stat_key}): numbers {bad} do not appear in STATS"))
    bad = _bad_numbers(brief.summary, allowed)
    if bad:
        problems.append(("summary", f"summary: numbers {bad} do not appear in STATS"))
    n_sent = sentence_count(brief.summary)
    if not 2 <= n_sent <= 3:
        problems.append(("summary", f"summary has {n_sent} sentences; it must have 2-3"))
    present = {f.dimension for f in stats.facts.values()}
    covered = {i.dimension for i in brief.insights if i.stat_key in stats.facts}
    for dim in sorted(present - covered):
        problems.append(("coverage", f"no insight covers the '{dim}' dimension; add one using a {dim} stat_key"))
    return problems


def validate_brief(state: ScoutState) -> dict[str, Any]:
    problems = check_brief(state["brief"], state["stats"], state)
    return {"brief_errors": [msg for _, msg in problems]}


def build_run_notes(state: ScoutState, model: str, extra_warnings: list[str]) -> RunNotes:
    stats: Optional[MarketStats] = state.get("stats")
    log = state.get("fetch_log", [])
    queries = list(dict.fromkeys(
        f"{e.query} | {e.where or e.country.upper() or '-'} | page {e.page} | {e.results} results"
        f"{' (total ' + str(e.total) + ')' if e.total is not None else ''}{' | ' + e.status if e.status != 'ok' else ''}"
        for e in log))
    assumptions = list(dict.fromkeys(state.get("assumptions", [])))
    if not jobs_are_live():
        assumptions.append("DEMO DATA: no Adzuna key was configured, so postings came from the built-in synthetic market. "
                           "Figures illustrate the pipeline and are not real market data.")
    assumptions.append("The hiring outlook is a demand-side proxy: Adzuna shows open jobs, not candidate supply.")
    models = [m for m in dict.fromkeys(state.get("models_used", []) + [model]) if m]
    return RunNotes(
        questions_and_answers=state.get("qa_log", []), search_queries=queries,
        fetch_attempts=state.get("fetch_attempt", 0) + 1, postings_fetched=state.get("n_fetched", 0),
        postings_after_dedupe=stats.n_after_dedupe if stats else 0,
        postings_analysed=stats.n_analysed if stats else 0, assumptions=assumptions,
        warnings=list(dict.fromkeys(state.get("warnings", []) + extra_warnings)),
        model=", ".join(models) or OFFLINE, data_source=data_source_label(), generated_at=datetime.now(),
    )


def finalize(state: ScoutState, config: RunnableConfig, *, store: Optional[BaseStore] = None) -> dict[str, Any]:
    brief: MarketBrief = state["brief"].model_copy(deep=True)
    stats: MarketStats = state["stats"]
    extra: list[str] = []
    problems = check_brief(brief, stats, state)
    if problems:
        bad_idx = {int(t) for t, _ in problems if t.isdigit()}
        if bad_idx:
            brief.insights = [ins for i, ins in enumerate(brief.insights) if i not in bad_idx]
            extra.append(f"Validation still failed after the retry limit; dropped {len(bad_idx)} insight(s) citing numbers not in the data.")
        template = _template(state)
        if any(t == "summary" for t, _ in problems):
            brief.summary = template.summary
            extra.append("Summary replaced by the deterministic template after failing validation.")
        have = {i.stat_key for i in brief.insights}
        for d in template.insights:
            if len(brief.insights) >= 3 and not any(t == "coverage" for t, _ in problems):
                break
            f = stats.facts.get(d.stat_key)
            if f and d.stat_key not in have and len(brief.insights) < 8:
                brief.insights.append(Insight(dimension=f.dimension, finding=d.finding[:240], stat_key=d.stat_key,
                                              confidence=Confidence(f.confidence), evidence_count=f.n,
                                              sample_posting_ids=f.posting_ids[:10]))
                have.add(d.stat_key)
        brief = MarketBrief.model_validate(brief.model_dump())
    brief.run_notes = build_run_notes(state, "", extra)

    if store is not None:
        req = state["request"]
        uid = user_id_of(config)
        prev = state.get("user_prefs") or UserPrefs()
        prefs = UserPrefs(currency=req.currency or prev.currency, country=req.country_code or prev.country,
                          auto_approve=bool(state.get("auto_approve")))
        store.put((PREFS_NS, uid), "prefs", prefs.model_dump())
    return {"brief": brief, "brief_markdown": render_markdown(brief), "warnings": extra}
