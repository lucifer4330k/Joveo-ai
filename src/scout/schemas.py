"""Every Pydantic model the agent uses.

Two families live here:
* LLM contracts (HiringRequest, ClarityAssessment, SearchPlan, BatchExtraction,
  BriefDraft, ...): what each structured LLM call must return.
* Data and output models (Posting, Stat, MarketStats, MarketBrief, ...): what
  the code computes and what the user finally receives.
"""
from __future__ import annotations

from datetime import datetime
from enum import Enum
from typing import Literal, Optional

from pydantic import BaseModel, Field, field_validator

# --------------------------------------------------------------------------
# Intake & clarification
# --------------------------------------------------------------------------

Seniority = Literal["intern", "junior", "mid", "senior", "lead", "unknown"]
WorkMode = Literal["remote", "hybrid", "on-site", "unknown"]
LocationScope = Literal["city", "state", "country", "unknown"]


class HiringRequest(BaseModel):
    """The hiring request, parsed into typed fields."""

    role: Optional[str] = Field(None, description="Job role/title the client is hiring for, e.g. 'Data Analyst'. Null if not given.")
    location: Optional[str] = Field(None, description="Location as the user wrote it, e.g. 'Bangalore' or 'Texas'. Null if not given.")
    country_code: Optional[str] = Field(None, description="Two-letter Adzuna country code for the location, lowercase (in, us, gb, ...). Null if unknown.")
    location_scope: LocationScope = Field("unknown", description="Whether location is a city, a state/region or a whole country.")
    seniority: Optional[Seniority] = Field(None, description="Seniority if stated.")
    work_mode: Optional[WorkMode] = Field(None, description="Remote, hybrid or on-site if stated.")
    currency: Optional[str] = Field(None, description="ISO currency code the user wants pay in, if stated (INR, USD, ...).")

    @field_validator("country_code")
    @classmethod
    def _lower(cls, v: Optional[str]) -> Optional[str]:
        return v.lower().strip() if v else v


class ClarityAssessment(BaseModel):
    is_clear: bool = Field(description="True only if role and location are specific enough to search.")
    ambiguities: list[str] = Field(default_factory=list, description="What is ambiguous, one short phrase each.")
    questions: list[str] = Field(default_factory=list, description="1-3 targeted questions for the user; empty when clear.")


class QA(BaseModel):
    question: str
    answer: str


class UserPrefs(BaseModel):
    currency: Optional[str] = None
    country: Optional[str] = None
    auto_approve: bool = False


# --------------------------------------------------------------------------
# Search plan
# --------------------------------------------------------------------------


class SearchPlan(BaseModel):
    title_variants: list[str] = Field(description="2-5 job titles to search, most specific first.")
    broader_titles: list[str] = Field(default_factory=list, description="0-3 broader titles used only if the search must be broadened.")
    where: str = Field(description="Adzuna 'where' value: city, state or region. Empty string means the whole country.")
    country: str = Field(description="Two-letter Adzuna country code, lowercase.")
    distance_km: Optional[int] = Field(None, description="Search radius in km around 'where'. Null for the default.")
    max_days_old: int = Field(30, description="Only postings newer than this many days (1-365).")
    target_postings: int = Field(150, description="Postings to aim for (10-1000).")
    min_relevant: int = Field(30, description="Relevant postings needed before analysis (1-500).")
    exclude_terms: list[str] = Field(default_factory=list, description="Title words that mark a posting as a different role.")

    @field_validator("title_variants")
    @classmethod
    def _variants(cls, v: list[str]) -> list[str]:
        cleaned = list(dict.fromkeys(t.strip() for t in v if t and t.strip()))
        if not 1 <= len(cleaned) <= 5:
            raise ValueError("title_variants must hold 1-5 non-empty titles")
        return cleaned

    @field_validator("country")
    @classmethod
    def _country(cls, v: str) -> str:
        return v.lower().strip()

    @field_validator("max_days_old")
    @classmethod
    def _days(cls, v: int) -> int:
        return min(max(int(v), 1), 365)

    @field_validator("target_postings")
    @classmethod
    def _target(cls, v: int) -> int:
        return min(max(int(v), 10), 1000)

    @field_validator("min_relevant")
    @classmethod
    def _min_rel(cls, v: int) -> int:
        return min(max(int(v), 1), 500)


# --------------------------------------------------------------------------
# Fetching
# --------------------------------------------------------------------------


class Posting(BaseModel):
    id: str
    title: str
    company: str = "Unknown"
    location: str = ""
    area: list[str] = Field(default_factory=list)
    created: Optional[datetime] = None
    salary_min: Optional[float] = None
    salary_max: Optional[float] = None
    salary_is_predicted: bool = False
    description: str = ""
    contract_time: Optional[str] = None
    contract_type: Optional[str] = None
    category: Optional[str] = None
    redirect_url: Optional[str] = None
    source_query: Optional[str] = None


class FetchEvent(BaseModel):
    attempt: int = 0
    query: str
    where: str
    country: str
    page: int
    results: int = 0
    total: Optional[int] = None
    status: Literal["ok", "error", "cached"] = "ok"
    latency_ms: int = 0
    error: Optional[str] = None


# --------------------------------------------------------------------------
# Batch extraction (one LLM call per batch of <= 50 postings)
# --------------------------------------------------------------------------


class PostingExtraction(BaseModel):
    posting_id: str
    skills: list[str] = Field(default_factory=list, description="Canonical skill names explicitly named in the posting.")
    seniority: Seniority = "unknown"
    work_mode: WorkMode = "unknown"
    pay_period_hint: Literal["hour", "month", "year", "unknown"] = "unknown"
    is_relevant: bool = Field(True, description="False if the posting is clearly a different role than requested.")


class ExtractionResult(BaseModel):
    """What the LLM returns for one batch."""

    items: list[PostingExtraction] = Field(description="One item per input posting, same posting_id.")


class BatchExtraction(BaseModel):
    items: list[PostingExtraction] = Field(default_factory=list)
    batch_id: int = 0
    ok: bool = True
    model: Optional[str] = None


class SkillMerge(BaseModel):
    raw: str
    canonical: str


class SkillCanonicalisation(BaseModel):
    """Proposed merges for skill names the alias table did not know."""

    merges: list[SkillMerge] = Field(default_factory=list, description="Only confident merges.")


# --------------------------------------------------------------------------
# Statistics (computed by code; the only numbers the brief may use)
# --------------------------------------------------------------------------


class Stat(BaseModel):
    key: str
    dimension: Literal["demand", "compensation", "skills"]
    label: str
    value: float | int | str | None
    display: str
    n: int = Field(0, description="Number of postings behind this figure.")
    posting_ids: list[str] = Field(default_factory=list)
    confidence: Literal["High", "Medium", "Low"] = "Low"
    note: Optional[str] = None


class EmployerCount(BaseModel):
    name: str
    count: int
    is_agency: bool = False
    posting_ids: list[str] = Field(default_factory=list)


class SkillCount(BaseModel):
    name: str
    count: int
    share: float
    posting_ids: list[str] = Field(default_factory=list)


class CompStats(BaseModel):
    currency: str
    period: Literal["year", "month", "hour"] = "year"
    n_disclosed: int = 0
    n_predicted_excluded: int = 0
    disclosure_share: float = 0.0
    p25: Optional[float] = None
    median: Optional[float] = None
    p75: Optional[float] = None
    inferred_period_share: float = 0.0
    dropped_outliers: int = 0
    posting_ids: list[str] = Field(default_factory=list)
    converted_from: Optional[str] = None


class OutlookScore(BaseModel):
    demand_points: int
    competition_points: int
    scarcity_points: int
    total: int
    rating: Literal["Favourable", "Competitive", "Hard to fill"]
    signals: dict[str, float | int | bool] = Field(default_factory=dict)


class MarketStats(BaseModel):
    n_fetched: int = 0
    n_after_dedupe: int = 0
    n_relevant: int = 0
    n_analysed: int = 0
    n_batches: int = 0
    market_count: Optional[int] = None
    broadened: bool = False
    recency: dict[str, int] = Field(default_factory=dict)
    top_employers: list[EmployerCount] = Field(default_factory=list)
    n_employers: int = 0
    comp: Optional[CompStats] = None
    skills: list[SkillCount] = Field(default_factory=list)
    seniority_mix: dict[str, int] = Field(default_factory=dict)
    work_mode_mix: dict[str, int] = Field(default_factory=dict)
    top_titles: list[tuple[str, int]] = Field(default_factory=list)
    facts: dict[str, Stat] = Field(default_factory=dict)
    outlook: Optional[OutlookScore] = None


# --------------------------------------------------------------------------
# Brief: the LLM writes words (BriefDraft); code assembles MarketBrief
# --------------------------------------------------------------------------


class InsightDraft(BaseModel):
    stat_key: str = Field(description="Key of the STATS fact this insight is built on, copied exactly.")
    finding: str = Field(description="One specific sentence (max ~35 words) using only numbers that appear in that fact.")


class BriefDraft(BaseModel):
    summary: str = Field(description="2-3 sentences on the market for this role and location.")
    insights: list[InsightDraft] = Field(description="4-7 insights covering demand, compensation and skills.")
    recommended_title: str = Field(description="Job title to advertise, chosen from the most common real titles.")
    lead_skills: list[str] = Field(description="3-6 skills to lead the job description with, chosen from the STATS skills list.")
    outlook_reason: str = Field(description="One line (max 160 characters) explaining the hiring outlook from its sub-scores.")


class Confidence(str, Enum):
    HIGH = "High"
    MEDIUM = "Medium"
    LOW = "Low"


class Outlook(str, Enum):
    FAVOURABLE = "Favourable"
    COMPETITIVE = "Competitive"
    HARD = "Hard to fill"


class Insight(BaseModel):
    dimension: Literal["demand", "compensation", "skills"]
    finding: str = Field(max_length=240)
    stat_key: str
    confidence: Confidence
    evidence_count: int = Field(ge=0)
    sample_posting_ids: list[str] = Field(default_factory=list, max_length=10)


class SalaryBand(BaseModel):
    currency: str
    period: Literal["year", "month", "hour"]
    low: float
    median: float
    high: float
    n_disclosed: int


class Recommendations(BaseModel):
    job_title: str
    salary_band: Optional[SalaryBand] = None
    lead_skills: list[str] = Field(default_factory=list, max_length=6)


class HiringOutlook(BaseModel):
    rating: Outlook
    reason: str = Field(max_length=160)
    score: int = Field(ge=0, le=6)
    confidence: Confidence = Confidence.MEDIUM


class RunNotes(BaseModel):
    questions_and_answers: list[QA] = Field(default_factory=list)
    search_queries: list[str] = Field(default_factory=list)
    fetch_attempts: int = 1
    postings_fetched: int = 0
    postings_after_dedupe: int = 0
    postings_analysed: int = 0
    assumptions: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    model: str = ""
    data_source: str = ""
    generated_at: datetime = Field(default_factory=datetime.now)


class MarketBrief(BaseModel):
    role: str
    location: str
    summary: str
    insights: list[Insight] = Field(min_length=3, max_length=8)
    recommendations: Recommendations
    hiring_outlook: HiringOutlook
    run_notes: RunNotes


SERIALIZABLE_MODELS = [
    HiringRequest, ClarityAssessment, QA, UserPrefs, SearchPlan, Posting, FetchEvent,
    PostingExtraction, ExtractionResult, BatchExtraction, SkillMerge, SkillCanonicalisation, Stat, EmployerCount,
    SkillCount, CompStats, OutlookScore, MarketStats, InsightDraft, BriefDraft,
    Confidence, Outlook, Insight, SalaryBand, Recommendations, HiringOutlook, RunNotes,
    MarketBrief,
]
