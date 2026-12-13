"""Pure analysis units: dedupe, relevance, salary, skills, confidence, outlook."""
from datetime import datetime, timedelta, timezone

from scout.analysis import confidence as conf
from scout.analysis.dedupe import dedupe, display_company, is_relevant, norm_company
from scout.analysis.demand import recency_buckets, top_employers
from scout.analysis.outlook import score_outlook
from scout.analysis.salary import annualise, compute_comp, fmt_money, infer_period, percentile
from scout.analysis.skills import count_skills, load_aliases, normalise
from scout.schemas import Posting

NOW = datetime(2026, 12, 13, tzinfo=timezone.utc)


def P(i, title="Data Analyst", company="Acme", loc="Bangalore, India", days=1, smin=None, smax=None,
      predicted=False, desc=""):
    return Posting(id=str(i), title=title, company=company, location=loc, created=NOW - timedelta(days=days),
                   salary_min=smin, salary_max=smax, salary_is_predicted=predicted, description=desc)


# ---- dedupe & relevance -----------------------------------------------------

def test_dedupe_exact_fingerprint_and_text():
    desc = "We are hiring a data analyst to build dashboards in SQL and Python for our growth team every day."
    ps = [P(1), P(1), P(2, company="Acme Pvt Ltd", days=3), P(3, company="Other", desc=desc),
          P(4, title="BI Analyst", company="Other", desc=desc), P(5, company="Beta")]
    kept, removed = dedupe(ps)
    assert {p.id for p in kept} == {"2", "3", "5"}  # 2 is the earliest copy of 1
    assert removed == 3


def test_dedupe_keeps_earliest_copy():
    kept, _ = dedupe([P(10, days=1), P(11, days=9)])
    assert [p.id for p in kept] == ["11"]


def test_company_normalisation():
    assert norm_company("Infosys Pvt. Ltd.") == norm_company("INFOSYS LIMITED") == "infosys"
    assert display_company("Wipro Ltd") == "Wipro"


def test_relevance_filter():
    v = ["Software Engineer", "Backend Engineer"]
    assert is_relevant("Senior Software Engineer II", v, ["civil"])
    assert is_relevant("Engineer, Software", v, [])
    assert not is_relevant("Civil Software Engineer", v, ["civil"])
    assert not is_relevant("Civil Engineer", v, ["civil"])
    assert not is_relevant("Sales Manager", v, [])


# ---- salary ------------------------------------------------------------------

def test_period_inference_text_beats_magnitude():
    assert infer_period(P(1, desc="Pay: $40-$45 per hour"), "unknown", "USD", 42) == ("hour", False)
    assert infer_period(P(1, desc="INR 60,000 per month"), "unknown", "INR", 60_000) == ("month", False)
    assert infer_period(P(1, desc="12 LPA"), "unknown", "INR", 12) == ("lpa", False)
    assert infer_period(P(1), "unknown", "USD", 35) == ("hour", True)
    assert infer_period(P(1), "unknown", "USD", 95_000) == ("year", True)


def test_annualise():
    assert annualise(50, "hour") == 104_000
    assert annualise(80_000, "month") == 960_000
    assert annualise(12, "lpa") == 1_200_000


def test_percentile():
    assert percentile([1, 2, 3, 4], 0.5) == 2.5
    assert percentile([5], 0.25) == 5


def test_comp_mixed_periods_and_predicted_excluded():
    ps = [P(1, smin=90_000, smax=110_000), P(2, smin=45, smax=55, desc="per hour"),
          P(3, smin=8_000, smax=9_000, desc="monthly"), P(4, smin=95_000, smax=105_000),
          P(5, smin=100_000, smax=120_000), P(6, smin=200_000, smax=200_000, predicted=True), P(7)]
    c = compute_comp(ps, {}, "USD")
    assert c.n_predicted_excluded == 1
    assert c.n_disclosed == 5
    assert c.median == 102_000  # 100k, 100k, 102k (monthly), 104k (hourly), 110k
    assert round(c.disclosure_share, 2) == round(5 / 7, 2)


def test_comp_too_few_salaries_gives_no_band():
    c = compute_comp([P(1, smin=50_000, smax=60_000), P(2)], {}, "USD")
    assert c.median is None and c.n_disclosed == 1


def test_comp_drops_implausible_values():
    ps = [P(i, smin=80_000, smax=90_000) for i in range(6)] + [P(99, smin=3, smax=4, desc="per annum")]
    c = compute_comp(ps, {}, "USD")
    assert c.dropped_outliers == 1 and c.n_disclosed == 6


def test_currency_conversion():
    ps = [P(i, smin=1_000_000, smax=1_000_000) for i in range(5)]
    c = compute_comp(ps, {}, "INR", "USD")
    assert c.currency == "USD" and c.converted_from == "INR" and 10_000 < c.median < 13_000


def test_money_format():
    assert fmt_money(1_250_000, "INR") == "₹12.5L"
    assert fmt_money(95_000, "USD") == "$95k"


# ---- skills ------------------------------------------------------------------

def test_skill_aliases_and_once_per_posting():
    per = {"1": ["Postgres", "PostgreSQL", "MS Excel"], "2": ["postgresql", "Excel"], "3": ["PowerBI"]}
    ranked, _ = count_skills(per, 3, load_aliases())
    by = {s.name: s.count for s in ranked}
    assert by["PostgreSQL"] == 2  # counted once in posting 1 despite two spellings
    assert by["Excel"] == 2 and by["Power BI"] == 1


def test_skill_fuzzy_merge_and_versions():
    assert normalise("Python 3.10") == "python"
    per = {"1": ["Kubernetees"], "2": ["Kubernetees"], "3": ["Kubernetes"]}
    ranked, _ = count_skills(per, 3, {})
    assert len(ranked) == 1 and ranked[0].count == 3


def test_unknown_frequent_skills_reported():
    per = {str(i): ["Quantum Widgets"] for i in range(4)}
    _, unknown = count_skills(per, 4, {})
    assert unknown == {"Quantum Widgets": 4}


# ---- demand ------------------------------------------------------------------

def test_recency_and_employers():
    ps = [P(1, days=2), P(2, days=10, company="Robert Half Staffing"), P(3, days=40, company="Robert Half Staffing")]
    assert recency_buckets(ps, NOW) == {"0-7 days": 1, "8-30 days": 1, "31+ days": 1}
    top, n = top_employers(ps)
    assert n == 2 and top[0].name == "Robert Half Staffing" and top[0].is_agency


# ---- confidence & outlook ---------------------------------------------------------

def test_confidence_thresholds():
    assert conf.demand_conf(30, False) == "High"
    assert conf.demand_conf(30, True) == "Medium"
    assert conf.demand_conf(9, False) == "Low"
    assert conf.salary_conf(25, 90, 100, 130, 0.0, False) == "High"
    assert conf.salary_conf(25, 50, 100, 150, 0.0, False) == "Medium"  # wide spread
    assert conf.salary_conf(25, 90, 100, 130, 0.5, False) == "Low"     # mostly inferred periods
    assert conf.skill_conf(40, 0.25, False) == "High"
    assert conf.skill_conf(40, 0.05, False) == "Low"


def test_outlook_bands():
    assert score_outlook(10, 5, 0.1, 1000, 10).rating == "Favourable"
    assert score_outlook(60, 30, 0.3, 1000, 60).rating == "Competitive"
    assert score_outlook(150, 50, 0.6, 1000, 150).rating == "Hard to fill"
    assert score_outlook(5, 2, 0.0, 20, 5).scarcity_points == 2  # niche
    assert score_outlook(0, 0, 0, None, 0).rating == "Hard to fill"
