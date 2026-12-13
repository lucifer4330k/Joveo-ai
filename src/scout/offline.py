"""Offline stand-ins for every LLM call.

They let the graph run end to end with no API key (demo mode, tests, CI).
Each mirrors the contract of its prompt so the surrounding nodes cannot tell
the difference. They are deliberately simple rules, not a hidden second
agent; run notes say when they were used.
"""
from __future__ import annotations

import json
import re
import uuid
from typing import Any, Optional

from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage, SystemMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatResult

from .knowledge import (
    AMBIGUOUS_ROLES, DEFAULT_READING, ROLE_FAMILIES, SENIORITY_WORDS, STATES,
    SOFT_SKILLS, ambiguous_root, is_ambiguous_role, lookup_location, role_family,
)
from .schemas import (
    QA, BriefDraft, ClarityAssessment, ExtractionResult, HiringRequest, InsightDraft,
    PostingExtraction, SearchPlan,
)

VAGUE = {"", "?", "any", "anything", "not sure", "unsure", "idk", "dont know", "don't know", "whatever",
         "you decide", "no idea", "either", "doesn't matter", "does not matter", "both", "all of them", "any of them",
         "no preference", "skip", "n/a", "na", "none", "dunno", "dont care", "don't care", "not really",
         "unknown", "hmm", "maybe", "no clue", "up to you", "anywhere", "any city", "any kind", "all"}
YES = {"yes", "y", "sure", "ok", "okay", "yep", "yeah", "fine", "go ahead", "correct", "that works"}


def is_vague(answer: str) -> bool:
    a = re.sub(r"[^a-z' /?]", "", (answer or "").lower()).strip()
    return a in VAGUE or len(a) < 2


# --------------------------------------------------------------------------
# Intake
# --------------------------------------------------------------------------

_CURRENCY = {"inr": "INR", "rupee": "INR", "rupees": "INR", "₹": "INR", "usd": "USD", "dollar": "USD",
             "dollars": "USD", "$": "USD", "gbp": "GBP", "pound": "GBP", "pounds": "GBP", "£": "GBP",
             "eur": "EUR", "euro": "EUR", "euros": "EUR", "€": "EUR"}


def parse_request(raw: str) -> HiringRequest:
    text = raw.strip()
    low = text.lower()
    currency = next((v for k, v in _CURRENCY.items() if re.search(rf"(?<![a-z]){re.escape(k)}(?![a-z])", low)), None)
    work_mode = "remote" if "remote" in low else "hybrid" if "hybrid" in low else "on-site" if re.search(r"on[- ]?site|in[- ]office", low) else None
    seniority = next((s for s, pat in [("intern", r"\bintern"), ("junior", r"\b(junior|jr|entry)"), ("lead", r"\b(lead|principal|staff)\b"),
                                       ("senior", r"\b(senior|sr)\b")] if re.search(pat, low)), None)
    cleaned = re.sub(r"\b(pay|salary|paid)\s+in\s+\w+|\bin\s+(inr|usd|gbp|eur)\b|\b(remote|hybrid|on[- ]?site)\b", " ", text, flags=re.I)
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" ,;-")
    parts = [p.strip(" ,;-") for p in re.split(r",|;|\s+-\s+|\s+in\s+|\s+at\s+|\s+based\s+in\s+", cleaned, maxsplit=1, flags=re.I) if p.strip(" ,;-")]
    role, location = (parts[0], parts[1]) if len(parts) == 2 else (parts[0] if parts else None, None)
    if location is None and role:
        words = role.split()
        for k in (3, 2, 1):  # "Data Analyst Bangalore" -> trailing location
            if len(words) > k and lookup_location(" ".join(words[-k:]))["scope"] != "unknown":
                role, location = " ".join(words[:-k]), " ".join(words[-k:])
                break
    if role and lookup_location(role)["scope"] in {"city", "state", "country"} and not location:
        role, location = None, role
    info = lookup_location(location)
    role = re.sub(r"\b(senior|sr\.?|junior|jr\.?|lead|principal)\s+", "", role or "", flags=re.I).strip() or None
    return HiringRequest(
        role=role.title() if role and role.islower() else role,
        location=info["name"] or location, country_code=info["country"],
        location_scope=info["scope"], seniority=seniority, work_mode=work_mode, currency=currency,
    )


def _answered(qa_log: list[QA], *needles: str) -> Optional[str]:
    for qa in reversed(qa_log):
        if any(n in qa.question.lower() for n in needles) and not is_vague(qa.answer):
            return qa.answer
    return None


def rule_questions(req: HiringRequest, qa_log: list[QA]) -> tuple[list[str], list[str]]:
    """Deterministic ambiguity checks used in every mode. Returns (ambiguities, questions)."""
    amb, qs = [], []
    if not req.role:
        amb.append("no role given")
        qs.append("Which role are you hiring for (for example, Data Analyst)?")
    elif is_ambiguous_role(req.role):
        root = ambiguous_root(req.role)
        opts = AMBIGUOUS_ROLES.get(root, AMBIGUOUS_ROLES.get(root.rstrip("s"), []))
        amb.append(f"'{req.role}' could mean {', '.join(o.lower() for o in opts)}")
        prior_vague = any("kind of" in q.question.lower() and is_vague(q.answer) for q in qa_log)
        if prior_vague:
            qs.append(f"Most '{req.role}' searches mean {DEFAULT_READING.get(root, req.role)}. Shall I use that, or do you mean "
                      f"{' or '.join(o.lower() for o in opts[1:3])}?")
        else:
            qs.append(f"Which kind of {root}: {', '.join(o.lower() for o in opts[:-1])} or {opts[-1].lower()}?")
    if not req.location:
        amb.append("no location given")
        qs.append("Where should I look: a city, a state or a whole country?")
    else:
        info = lookup_location(req.location)
        if info["unsupported"]:
            amb.append(f"'{req.location}' is not covered by the jobs API")
            names = "India, United States, United Kingdom, Singapore, Germany, Canada, Australia"
            qs.append(f"Our jobs data does not cover {req.location}. Which supported country or city should I use instead (e.g. {names})?")
        elif req.location_scope == "state" and not _answered(qa_log, req.location.lower(), "whole of", "specific city"):
            cities = STATES.get(req.location.lower(), ("", []))[1][:3]
            amb.append(f"'{req.location}' could mean the whole state or one city")
            qs.append(f"Should I cover the whole of {req.location}, or a specific city such as {', '.join(cities) or 'its capital'}?")
        elif not req.country_code and info["scope"] == "unknown":
            amb.append(f"could not place '{req.location}' in a supported country")
            qs.append(f"Which country is {req.location} in?")
    return amb, qs[:3]


def assess(req: HiringRequest, qa_log: list[QA]) -> ClarityAssessment:
    amb, qs = rule_questions(req, qa_log)
    return ClarityAssessment(is_clear=not qs, ambiguities=amb, questions=qs)


def merge_answers(req: HiringRequest, qa: list[QA]) -> HiringRequest:
    r = req.model_copy()
    for item in qa:
        q, a = item.question.lower(), item.answer.strip()
        al = a.lower()
        if is_vague(a):
            continue
        if "kind of" in q or "shall i use" in q:
            root = ambiguous_root(r.role or "")
            if al in YES or al.startswith("yes"):
                r.role = DEFAULT_READING.get(root, r.role)
            elif root and root in al and len(al.split()) <= 4:
                r.role = a.title() if a.islower() else a
            else:
                opts = AMBIGUOUS_ROLES.get(root, [])
                hit = next((o for o in opts if o.split()[0].lower() in al), None)
                words = re.findall(r"[a-z]+", al)
                if hit:
                    r.role = f"{hit.split(' /')[0].split(' (')[0]} {root.title()}"
                elif words and len(words) <= 3 and not {"whole", "state", "city", "entire"} & set(words):
                    r.role = f"{words[0].title()} {root.title()}"
        elif "which role" in q:
            r.role = a
        elif "whole of" in q or "specific city" in q or "where should i look" in q or "which supported" in q or "which country" in q:
            if re.search(r"\b(whole|entire|all|statewide|state|everywhere|across)\b", al) and "city" not in al:
                r.location_scope = "state" if r.location_scope == "state" else r.location_scope
                continue
            info = lookup_location(a)
            if info["scope"] != "unknown" and not info["unsupported"]:
                r.location, r.location_scope, r.country_code = info["name"], info["scope"], info["country"]
            elif "which country" in q:
                cc = lookup_location(a)["country"]
                r.country_code = cc or r.country_code
            elif "where should i look" in q:
                r.location, r.location_scope = a, "unknown"
    return r


# --------------------------------------------------------------------------
# Planning
# --------------------------------------------------------------------------


def plan(req: HiringRequest, default_days: int, target: int, min_rel: int) -> SearchPlan:
    fam = role_family(req.role)
    role = req.role or "Associate"
    if fam:
        spec = ROLE_FAMILIES[fam]
        variants = [role] + [v for v in spec["variants"] if v.lower() != role.lower()]
        broader, exclude = spec["broader"], spec["exclude"]
    else:
        core = " ".join(w for w in role.split() if w.lower() not in SENIORITY_WORDS) or role
        variants, broader, exclude = [role, core], [core.split()[-1]], []
    where = "" if req.location_scope == "country" else (req.location or "")
    return SearchPlan(title_variants=variants[:4], broader_titles=broader[:3], where=where,
                      country=req.country_code or "", distance_km=None, max_days_old=default_days,
                      target_postings=target, min_relevant=min_rel, exclude_terms=exclude)


# --------------------------------------------------------------------------
# Gather: a scripted tool-calling model with the same interface as Claude
# --------------------------------------------------------------------------

_RESULT_RE = re.compile(r"^(\d+) results \(total (\d+|None)\)")


class ScriptedToolCaller(BaseChatModel):
    """Decides search_jobs calls from the plan and previous results, like the LLM would."""

    @property
    def _llm_type(self) -> str:
        return "scripted-tool-caller"

    def bind_tools(self, tools: Any, **kwargs: Any) -> "ScriptedToolCaller":
        return self

    def _generate(self, messages: list[BaseMessage], stop=None, run_manager=None, **kwargs) -> ChatResult:
        system = next((m.content for m in messages if isinstance(m, SystemMessage)), "")
        plan_json = re.search(r"SEARCH PLAN \(JSON\):\s*(\{.*?\})\s*\n\s*Goal", system, re.S)
        plan = json.loads(plan_json.group(1)) if plan_json else {}
        budget = int(re.search(r"budget of (\d+)", system).group(1)) if "budget of" in system else 6
        target = int(re.search(r"about (\d+) relevant", system).group(1)) if "relevant postings" in system else 150

        calls: dict[str, dict] = {}
        for m in messages:
            if isinstance(m, AIMessage):
                for tc in m.tool_calls:
                    calls[tc["id"]] = {"what": tc["args"].get("what"), "page": tc["args"].get("page", 1)}
        results: dict[tuple, tuple[int, int]] = {}
        for m in messages:
            if isinstance(m, ToolMessage) and m.tool_call_id in calls:
                c = calls[m.tool_call_id]
                mm = _RESULT_RE.match(str(m.content))
                n, total = (int(mm.group(1)), int(mm.group(2)) if mm.group(2) != "None" else 0) if mm else (0, 0)
                results[(c["what"], c["page"])] = (n, total)

        used = len(calls)
        collected = sum(n for n, _ in results.values())
        remaining = budget - used
        if collected >= target or remaining <= 0:
            return self._reply(f"Stopping: {collected} postings collected across {used} calls.")
        pending = [(v, 1) for v in plan.get("title_variants", []) if (v, 1) not in results]
        if not pending:
            for (what, page), (n, total) in sorted(results.items(), key=lambda kv: -kv[1][1]):
                if n >= 50 and total > page * 50 and (what, page + 1) not in results:
                    pending.append((what, page + 1))
        if not pending:
            return self._reply(f"Stopping: no more useful pages ({collected} postings collected).")
        tool_calls = []
        for what, page in pending[:remaining]:
            args = {"what": what, "where": plan.get("where", ""), "country": plan.get("country", ""), "page": page,
                    "max_days_old": plan.get("max_days_old", 30)}
            if plan.get("distance_km"):
                args["distance_km"] = plan["distance_km"]
            if plan.get("exclude_terms"):
                args["what_exclude"] = " ".join(plan["exclude_terms"])
            tool_calls.append({"name": "search_jobs", "args": args, "id": f"call_{uuid.uuid4().hex[:12]}", "type": "tool_call"})
        return ChatResult(generations=[ChatGeneration(message=AIMessage(content="", tool_calls=tool_calls))])

    @staticmethod
    def _reply(text: str) -> ChatResult:
        return ChatResult(generations=[ChatGeneration(message=AIMessage(content=text))])


# --------------------------------------------------------------------------
# Extraction
# --------------------------------------------------------------------------

_SKIP_TERMS = {"r", "go", "ts", "rest", "epic", "stats", "node", "js", "ml", "elt", "unix", "spark"}


def _lexicon() -> list[tuple[str, re.Pattern]]:
    from .analysis.skills import load_aliases
    terms = set(load_aliases()) | {s.lower() for spec in ROLE_FAMILIES.values() for s in spec["skills"]}
    terms |= {"js", "k8s", "ml", "powerbi", "sklearn", "react.js", "nodejs", "staad.pro", "dashboards", "advanced excel",
              "patient care", "medication administration", "b2b sales", "lead generation", "account management",
              "stakeholder management", "user research", "roadmapping", "product strategy", "gd&t", "fea",
              "six sigma", "lean manufacturing", "project management", "construction management", "surveying",
              "structural analysis", "pe license", "ms project", "teamwork", "customer service", "problem solving",
              "time management", "critical care", "triage", "wound care", "negotiation", "cold calling",
              "hubspot", "ansible", "jenkins", "prometheus", "bash", "catia", "ansys", "matlab", "creo", "revit"}
    terms -= {"r", "go", "ts", "rest", "epic", "stats", "elt", "unix", "node"}
    out = []
    for t in sorted(terms, key=len, reverse=True):
        out.append((t, re.compile(rf"(?<![A-Za-z0-9]){re.escape(t)}(?![A-Za-z0-9])", re.I)))
    return out


_LEX: list | None = None


def extract(postings: list[dict], target_role: str) -> ExtractionResult:
    global _LEX
    _LEX = _LEX or _lexicon()
    items = []
    for p in postings:
        text = f"{p['title']}. {p.get('snippet', '')}"
        found, spans = [], []
        for term, pat in _LEX:
            for m in pat.finditer(text):
                if any(s <= m.start() < e for s, e in spans):
                    continue
                spans.append((m.start(), m.end()))
                found.append(m.group(0))
                break
        tl = p["title"].lower()
        seniority = ("intern" if "intern" in tl else "lead" if re.search(r"\b(lead|principal|staff|head)\b", tl)
                     else "senior" if re.search(r"\b(senior|sr)\b", tl) else "junior" if re.search(r"\b(junior|jr|graduate|entry)\b", tl)
                     else "mid")
        low = text.lower()
        mode = "remote" if "remote" in low else "hybrid" if "hybrid" in low else "on-site" if re.search(r"on-site|onsite", low) else "unknown"
        period = ("hour" if re.search(r"per hour|/hr|hourly", low) else "month" if re.search(r"per month|monthly", low)
                  else "year" if re.search(r"per annum|lpa|annual|per year", low) else "unknown")
        items.append(PostingExtraction(posting_id=p["id"], skills=found[:12], seniority=seniority, work_mode=mode,
                                       pay_period_hint=period, is_relevant=True))
    return ExtractionResult(items=items)


# --------------------------------------------------------------------------
# Brief (template writer; also the deterministic fallback in live mode)
# --------------------------------------------------------------------------


def write_brief(facts: dict, role: str, location: str, outlook: dict, top_titles: list, skills: list[str]) -> BriefDraft:
    f = {k: v for k, v in facts.items()}

    def d(key: str) -> Optional[str]:
        return f[key]["display"] if key in f else None

    insights: list[InsightDraft] = []
    n_rel = d("demand.relevant_postings") or "0"
    if n_rel == "0":
        why = (f["demand.relevant_postings"].get("note") or "") if "demand.relevant_postings" in f else ""
        if "not covered" in why:
            summary = (f"{location} is not covered by the jobs API, so no {role} postings could be fetched. "
                       f"Re-run the brief for a supported country or a nearby covered city.")
        else:
            summary = (f"No relevant {role} postings were found in {location}, even after broadening the search. "
                       f"There is no evidence to size the market or the pay; treat this as a signal that the role is rare here or titled differently.")
        for key in ("demand.relevant_postings", "comp.disclosure_share", "skills.none"):
            if key in f:
                insights.append(InsightDraft(stat_key=key, finding=f"{f[key]['label']}: {f[key]['display']}."))
        return BriefDraft(summary=summary, insights=insights, recommended_title=role, lead_skills=[],
                          outlook_reason="No relevant postings were found, so treat the role as hard to fill and widen the title or location.")

    if "demand.relevant_postings" in f:
        broad = " (including broader titles and a wider area, after broadening the search)" if f["demand.relevant_postings"].get("note") else ""
        mc = f"; Adzuna lists {d('demand.market_count')} ads across the searched titles" if "demand.market_count" in f else ""
        insights.append(InsightDraft(stat_key="demand.relevant_postings",
                                     finding=f"{n_rel} relevant {role} postings were analysed in {location}{broad}{mc}."))
    if "demand.recent_7d_share" in f:
        insights.append(InsightDraft(stat_key="demand.recent_7d_share",
                                     finding=f"{d('demand.recent_7d_share')} of these postings were published in the last 7 days, so demand is active right now."))
    if "demand.top_employer" in f:
        emp = f["demand.distinct_employers"]["display"] if "demand.distinct_employers" in f else None
        tail = f", out of {emp} distinct employers hiring" if emp else ""
        insights.append(InsightDraft(stat_key="demand.top_employer", finding=f"The most active employer is {d('demand.top_employer')}{tail}."))
    if "comp.median_annual" in f:
        rng = f", and the middle 50% of disclosed salaries fall within {d('comp.range_annual')}" if "comp.range_annual" in f else ""
        insights.append(InsightDraft(stat_key="comp.median_annual",
                                     finding=f"The median disclosed annual pay is {d('comp.median_annual')}{rng}."))
    if "comp.disclosure_share" in f:
        share = float(f["comp.disclosure_share"]["value"] or 0)
        text = (f"Only {d('comp.disclosure_share')} of postings disclose a salary, so a stated pay range helps an ad stand out."
                if share < 0.4 else f"{d('comp.disclosure_share')} of postings disclose a salary, so candidates can compare offers easily.")
        insights.append(InsightDraft(stat_key="comp.disclosure_share", finding=text))
    for i in (1, 2):
        key = f"skills.top_{i}"
        if key in f:
            insights.append(InsightDraft(stat_key=key, finding=f"{f[key]['value']} is requested in {f[key]['display'].split('(')[-1].rstrip(')')}."))

    pay = (f"the median disclosed salary is {d('comp.median_annual')}" if "comp.median_annual" in f
           else f"only {d('comp.disclosure_share') or 'a few'} of postings disclose pay, too few for a reliable range")
    skills = [s for s in skills if s not in SOFT_SKILLS] or skills
    lead = ", ".join(skills[:3]) if skills else "the core skills of the role"
    summary = (f"We found {n_rel} relevant {role} postings in {location}, "
               f"{'with ' + d('demand.recent_7d_share') + ' posted in the last 7 days' if 'demand.recent_7d_share' in f else 'from recent weeks'}. "
               f"On pay, {pay}. Job descriptions should lead with {lead}.")
    word = {0: "low", 1: "moderate", 2: "high"}
    reason = (f"{word[outlook.get('demand_points', 0)].capitalize()} demand, {word[outlook.get('competition_points', 0)]} employer "
              f"competition and {word[outlook.get('scarcity_points', 0)]} profile scarcity.")
    title = top_titles[0][0] if top_titles else role
    return BriefDraft(summary=summary, insights=insights[:7], recommended_title=title, lead_skills=skills[:5],
                      outlook_reason=reason[:160])
