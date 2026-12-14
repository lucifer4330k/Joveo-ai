"""Nodes 9-10: analyse_batch (parallel LLM extraction via Send) and aggregate
(deterministic statistics; every number carries the posting ids behind it)."""
from __future__ import annotations

import json
import logging
import re
from collections import Counter
from datetime import datetime, timezone
from typing import Any

from .. import offline
from ..analysis import confidence as conf
from ..analysis.demand import recency_buckets, top_employers
from ..analysis.salary import compute_comp, fmt_money
from ..analysis.skills import count_skills, load_aliases, normalise, save_learned
from ..config import SNIPPET_CHARS, llm_is_live
from ..knowledge import ADZUNA_COUNTRIES, SENIORITY_WORDS
from ..llm import load_prompt, structured
from ..schemas import (
    BatchExtraction, ExtractionResult, MarketStats, Posting, PostingExtraction, SkillCanonicalisation, Stat,
)
from ..analysis.outlook import score_outlook
from ..state import BatchInput, ScoutState
from ..tools.fx import get_rates

log = logging.getLogger(__name__)


def compact(postings: dict[str, Posting], ids: list[str]) -> list[dict]:
    """The only view of a posting the extraction LLM ever sees."""
    return [{"id": p.id, "title": p.title, "company": p.company, "snippet": p.description[:SNIPPET_CHARS]}
            for p in (postings[i] for i in ids)]


def analyse_batch(payload: BatchInput) -> dict[str, Any]:
    batch_id, items = payload["batch_id"], payload["postings"]
    role = payload.get("target_role", "")
    user = f"TARGET ROLE: {role}\nPOSTINGS ({len(items)}):\n{json.dumps(items, ensure_ascii=False)}"
    try:
        result, model = structured(ExtractionResult, load_prompt("extract"), user, lambda: offline.extract(items, role))
    except Exception as exc:  # malformed output after retries and the fallback model
        log.warning("batch %s extraction failed", batch_id, exc_info=True)
        return {"batch_results": [BatchExtraction(batch_id=batch_id, ok=False)],
                "warnings": [f"Batch {batch_id} ({len(items)} postings) was skipped: extraction failed ({exc.__class__.__name__})."]}
    wanted = {p["id"] for p in items}
    got = [i for i in result.items if i.posting_id in wanted]
    warnings = []
    missing = wanted - {i.posting_id for i in got}
    if missing:
        warnings.append(f"Batch {batch_id}: the model skipped {len(missing)} of {len(items)} postings; they count for demand and pay but not skills.")
    return {"batch_results": [BatchExtraction(items=got, batch_id=batch_id, ok=True, model=model)],
            "warnings": warnings, "models_used": [model]}


_SEN_RE = re.compile(r"\b(" + "|".join(sorted(SENIORITY_WORDS, key=len, reverse=True)) + r")\b\.?", re.I)


def base_title(title: str) -> str:
    t = re.sub(r"\s*[-–(|].*$", "", title)
    t = _SEN_RE.sub(" ", t)
    return re.sub(r"\s+", " ", t).strip(" ,.-") or title


def _pct(x: float) -> str:
    return f"{round(x * 100)}%"


def _canonicalise_unknown(unknown: dict[str, int]) -> list[str]:
    """One LLM call to name the frequent skills the alias table missed."""
    if not unknown or not llm_is_live():
        return []
    try:
        res, _ = structured(SkillCanonicalisation, load_prompt("canonical_skills"),
                            json.dumps(sorted(unknown)), lambda: SkillCanonicalisation())
    except RuntimeError:
        return []
    asked = {normalise(u) for u in unknown}  # only accept merges for names we actually asked about
    merges = {m.raw: m.canonical for m in res.merges
              if normalise(m.raw) in asked and m.canonical and m.raw != m.canonical}
    if merges:
        save_learned(merges)
    return [f"{k} -> {v}" for k, v in merges.items()]


def aggregate(state: ScoutState) -> dict[str, Any]:
    postings: dict[str, Posting] = state.get("postings", {})
    req = state["request"]
    plan = state["search_plan"]
    broadened = state.get("fetch_attempt", 0) > 0
    batches = state.get("batch_results", [])
    extractions: dict[str, PostingExtraction] = {i.posting_id: i for b in batches if b.ok for i in b.items}
    flagged = {pid for pid, e in extractions.items() if not e.is_relevant}
    relevant = [pid for pid in state.get("relevant_ids", []) if pid in postings and pid not in flagged]
    rel_posts = [postings[pid] for pid in relevant]
    analysed = [pid for pid in relevant if pid in extractions]
    warnings: list[str] = []
    assumptions: list[str] = []
    if flagged:
        assumptions.append(f"{len(flagged)} postings were dropped as a different role by the extraction step.")

    n_after_dedupe = len(postings) - state.get("dedupe_removed", 0)
    stats = MarketStats(n_fetched=state.get("n_fetched", 0), n_after_dedupe=n_after_dedupe, n_relevant=len(relevant),
                        n_analysed=len(analysed), n_batches=len(batches), market_count=state.get("market_count"),
                        broadened=broadened)
    note = "From a broadened search (see run notes)." if broadened else None
    facts: dict[str, Stat] = {}
    sample = relevant[:10]

    def add(key, dim, label, value, display, n, ids, level, extra_note=None):
        facts[key] = Stat(key=key, dimension=dim, label=label, value=value, display=display, n=n,
                          posting_ids=ids[:10], confidence=level, note=extra_note or note)

    # ---- Demand ---------------------------------------------------------------
    n = len(relevant)
    add("demand.relevant_postings", "demand", "Relevant postings analysed", n, f"{n:,}", n, sample, conf.demand_conf(n, broadened))
    if not rel_posts:
        if plan.country not in ADZUNA_COUNTRIES:
            facts["demand.relevant_postings"].note = "Location not covered by the jobs API."
        add("comp.disclosure_share", "compensation", "Postings that disclose pay", 0, "no data", 0, [], "Low")
        add("skills.none", "skills", "Skills evidence", 0, "no postings to analyse", 0, [], "Low")
        stats.outlook = score_outlook(0, 0, 0.0, stats.market_count, 0)
        stats.facts = facts
        warnings.append("No relevant postings were found after all retries; the brief contains no market figures.")
        return {"stats": stats, "warnings": warnings, "assumptions": assumptions}

    if stats.market_count is not None:
        add("demand.market_count", "demand", "Matching ads on Adzuna across the searched titles", stats.market_count,
            f"{stats.market_count:,}", n, sample, conf.demand_conf(n, broadened),
            "Sum of Adzuna's totals for each searched title (titles can overlap); only a sample was fetched.")
    now = datetime.now(timezone.utc)
    stats.recency = recency_buckets(rel_posts, now)
    recent7 = [p.id for p in rel_posts if p.created and (now - (p.created if p.created.tzinfo else p.created.replace(tzinfo=timezone.utc))).days <= 7]
    recent30 = [p.id for p in rel_posts if p.created and (now - (p.created if p.created.tzinfo else p.created.replace(tzinfo=timezone.utc))).days <= 30]
    add("demand.recent_7d_share", "demand", "Share posted in the last 7 days", round(len(recent7) / n, 3),
        _pct(len(recent7) / n), n, recent7, conf.demand_conf(n, broadened))
    add("demand.recent_30d_count", "demand", "Postings from the last 30 days", len(recent30), f"{len(recent30):,}", n,
        recent30, conf.demand_conf(n, broadened))
    stats.top_employers, stats.n_employers = top_employers(rel_posts)
    if stats.top_employers:
        top = stats.top_employers[0]
        add("demand.top_employer", "demand", "Most active employer", top.name, f"{top.name} ({top.count} postings)",
            n, top.posting_ids, conf.employer_conf(n, top.count, broadened))
        add("demand.distinct_employers", "demand", "Distinct employers hiring", stats.n_employers, f"{stats.n_employers:,}",
            n, sample, conf.demand_conf(n, broadened))
        agencies = [pid for e in stats.top_employers if e.is_agency for pid in e.posting_ids]
        agency_n = sum(e.count for e in stats.top_employers if e.is_agency)
        if agency_n:
            add("demand.agency_share", "demand", "Top-10 employer postings placed by staffing agencies",
                round(agency_n / n, 3), _pct(agency_n / n), n, agencies, conf.demand_conf(n, broadened))

    # ---- Mix (seniority, work mode) from extraction --------------------------------
    if analysed:
        stats.seniority_mix = dict(Counter(extractions[pid].seniority for pid in analysed).most_common())
        stats.work_mode_mix = dict(Counter(extractions[pid].work_mode for pid in analysed).most_common())
        senior_ids = [pid for pid in analysed if extractions[pid].seniority in {"senior", "lead"}]
        remote_ids = [pid for pid in analysed if extractions[pid].work_mode in {"remote", "hybrid"}]
        na = len(analysed)
        add("demand.senior_share", "demand", "Postings asking for senior or lead profiles", round(len(senior_ids) / na, 3),
            _pct(len(senior_ids) / na), na, senior_ids, conf.demand_conf(na, broadened))
        add("demand.flexible_share", "demand", "Postings offering remote or hybrid work", round(len(remote_ids) / na, 3),
            _pct(len(remote_ids) / na), na, remote_ids, conf.demand_conf(na, broadened))
    stats.top_titles = Counter(base_title(p.title) for p in rel_posts).most_common(5)

    # ---- Compensation (code only) -----------------------------------------------------------
    local = ADZUNA_COUNTRIES.get(plan.country, ("", "USD"))[1]
    hints = {pid: e.pay_period_hint for pid, e in extractions.items()}
    rates, rates_date, rates_source = (get_rates() if req.currency and req.currency != local
                                       else (None, "", ""))  # only fetch rates when converting
    comp = compute_comp(rel_posts, hints, local, req.currency, rates)
    stats.comp = comp
    if comp.converted_from:
        assumptions.append(f"Pay converted from {comp.converted_from} to {comp.currency} using {rates_source} "
                           f"dated {rates_date}.")
    if comp.inferred_period_share:
        assumptions.append(f"{_pct(comp.inferred_period_share)} of disclosed salaries had no stated period; it was inferred from magnitude.")
    if comp.n_predicted_excluded:
        assumptions.append(f"{comp.n_predicted_excluded} Adzuna-predicted salaries were excluded from pay statistics.")
    disclosed_ids = comp.posting_ids
    add("comp.disclosure_share", "compensation", "Postings that disclose pay", comp.disclosure_share,
        _pct(comp.disclosure_share), n, disclosed_ids, conf.disclosure_conf(n, broadened))
    if comp.median is not None:
        level = conf.salary_conf(comp.n_disclosed, comp.p25, comp.median, comp.p75, comp.inferred_period_share, broadened)
        add("comp.median_annual", "compensation", f"Median disclosed annual pay ({comp.currency})", comp.median,
            fmt_money(comp.median, comp.currency), comp.n_disclosed, disclosed_ids, level)
        add("comp.range_annual", "compensation", f"Middle 50% of disclosed annual pay ({comp.currency})",
            f"{comp.p25}-{comp.p75}", f"{fmt_money(comp.p25, comp.currency)} – {fmt_money(comp.p75, comp.currency)}",
            comp.n_disclosed, disclosed_ids, level)
    else:
        warnings.append(f"Only {comp.n_disclosed} usable disclosed salaries (minimum 5): no salary band reported.")

    # ---- Skills (LLM-extracted names, counted by code) -------------------------------------
    per_posting = {pid: extractions[pid].skills for pid in analysed}
    aliases = load_aliases()
    ranked, unknown = count_skills(per_posting, len(analysed), aliases)
    learned = _canonicalise_unknown(unknown)
    if learned:
        assumptions.append(f"Merged skill spellings proposed by the LLM: {'; '.join(learned[:5])}.")
        ranked, _ = count_skills(per_posting, len(analysed), load_aliases())
    stats.skills = ranked[:15]
    for i, s in enumerate(ranked[:8], start=1):
        add(f"skills.top_{i}", "skills", f"Skill #{i} by share of postings", s.name,
            f"{s.name} ({_pct(s.share)} of {len(analysed)} postings)", s.count, s.posting_ids,
            conf.skill_conf(len(analysed), s.share, broadened))
    if not ranked:
        add("skills.none", "skills", "Skills evidence", 0, "no skills extracted", 0, [], "Low")

    # ---- Outlook (rules) -----------------------------------------------------------------
    senior_share = facts["demand.senior_share"].value if "demand.senior_share" in facts else 0.0
    stats.outlook = score_outlook(len(recent30), stats.n_employers, float(senior_share), stats.market_count, n)
    stats.facts = facts
    return {"stats": stats, "warnings": warnings, "assumptions": assumptions}
