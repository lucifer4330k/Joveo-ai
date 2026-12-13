"""Tunable thresholds, budgets and runtime mode detection.

Every number the agent uses to make a routing decision lives here, so the
README can quote them and tests can override them in one place.
"""
from __future__ import annotations

import os
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parents[2]
load_dotenv(ROOT / ".env")

DATA_DIR = Path(os.getenv("SCOUT_DATA_DIR", ROOT / "data"))
DATA_DIR.mkdir(parents=True, exist_ok=True)

# ---- Loop caps (every loop in the graph has a counter in state) -----------
MAX_CLARIFY_ROUNDS = 2      # clarify -> intake loop
MAX_FETCH_RETRIES = 2       # broaden -> gather loop
TOOL_CALL_BUDGET = 6        # search_jobs calls per fetch attempt
MAX_BRIEF_ATTEMPTS = 2      # write_brief -> validate_brief loop
RECURSION_LIMIT = 150       # hard stop on graph supersteps; a full worst-case run needs ~60

# ---- Web server guards (see README "Deploying") --------------------------
BASIC_AUTH = os.getenv("SCOUT_BASIC_AUTH", "")                  # "user:password"; empty = open
MAX_ACTIVE_RUNS = int(os.getenv("SCOUT_MAX_ACTIVE_RUNS", "3"))  # concurrent graph runs
RUNS_PER_HOUR = int(os.getenv("SCOUT_RUNS_PER_HOUR", "30"))     # new runs, whole server
ENABLE_DOCS = os.getenv("SCOUT_ENABLE_DOCS", "").strip().lower() in {"1", "true", "yes", "on"}

# ---- Search plan defaults -------------------------------------------------
DEFAULT_MAX_DAYS_OLD = 30
TARGET_POSTINGS = 150
MIN_RELEVANT = 30           # "enough postings?" threshold
RESULTS_PER_PAGE = 50       # Adzuna maximum

# ---- Analysis -------------------------------------------------------------
BATCH_SIZE = 50             # postings per parallel analyse_batch branch
SNIPPET_CHARS = 600         # description characters sent to the LLM
MIN_SALARIES_FOR_BAND = 5   # below this, no salary band is reported
SKILL_FUZZY_THRESHOLD = 92  # rapidfuzz token_sort_ratio for merging variants
HOURS_PER_YEAR = 2080

# ---- Models ---------------------------------------------------------------
PRIMARY_MODEL = os.getenv("SCOUT_MODEL", "anthropic:claude-sonnet-5-5")
FALLBACK_MODEL = os.getenv("SCOUT_FALLBACK_MODEL", "anthropic:claude-haiku-5-5")

_PROVIDER_KEYS = {
    "anthropic": "ANTHROPIC_API_KEY",
    "openai": "OPENAI_API_KEY",
    "google_genai": "GOOGLE_API_KEY",
}


def _flag(name: str) -> bool:
    return os.getenv(name, "").strip().lower() in {"1", "true", "yes", "on"}


def llm_is_live() -> bool:
    """True when a real LLM provider key is configured and offline mode is off."""
    if _flag("SCOUT_OFFLINE"):
        return False
    provider = PRIMARY_MODEL.split(":", 1)[0] if ":" in PRIMARY_MODEL else "anthropic"
    return bool(os.getenv(_PROVIDER_KEYS.get(provider, "ANTHROPIC_API_KEY")))


def jobs_are_live() -> bool:
    """True when Adzuna credentials are configured and offline mode is off."""
    if _flag("SCOUT_OFFLINE"):
        return False
    return bool(os.getenv("ADZUNA_APP_ID") and os.getenv("ADZUNA_APP_KEY"))


def model_label() -> str:
    return PRIMARY_MODEL if llm_is_live() else "offline-heuristic (no LLM key set)"


def data_source_label() -> str:
    return "Adzuna Search API" if jobs_are_live() else "Demo job market (synthetic, no Adzuna key set)"
