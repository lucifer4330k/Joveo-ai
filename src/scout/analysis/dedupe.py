"""Three-level deduplication and the relevance filter (pure functions)."""
from __future__ import annotations

import hashlib
import re
from datetime import datetime

from ..knowledge import SENIORITY_WORDS
from ..schemas import Posting

_COMPANY_SUFFIXES = r"\b(pvt|private|ltd|limited|inc|incorporated|llc|llp|corp|corporation|co|company|plc|gmbh|technologies|technology|solutions|services|india|group)\b"
_STOP = {"and", "of", "the", "a", "an", "for", "to", "in", "with", "&", "-", "/"}


def norm_text(s: str | None) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9+#/ ]", " ", (s or "").lower())).strip()


def norm_company(name: str | None) -> str:
    n = norm_text(name)
    n = re.sub(_COMPANY_SUFFIXES, " ", n)
    return re.sub(r"\s+", " ", n).strip() or "unknown"


def display_company(name: str | None) -> str:
    """Readable company name with legal suffixes trimmed ('Acme Pvt Ltd' -> 'Acme')."""
    raw = (name or "Unknown").strip()
    trimmed = re.sub(r"[,.]?\s*\b(Pvt\.?|Private|Ltd\.?|Limited|Inc\.?|LLC|LLP|Corp\.?|PLC|GmbH)\b\.?", "", raw, flags=re.I)
    return re.sub(r"\s+", " ", trimmed).strip(" ,.-") or raw


def _stem(tok: str) -> str:
    return tok[:-1] if len(tok) > 3 and tok.endswith("s") else tok


def title_tokens(title: str) -> set[str]:
    return {_stem(t) for t in norm_text(title).split() if t not in _STOP}


def core_tokens(title: str) -> set[str]:
    return {t for t in title_tokens(title) if t not in SENIORITY_WORDS}


def _city(p: Posting) -> str:
    return norm_text(p.location.split(",")[0]) if p.location else ""


def dedupe(postings: list[Posting]) -> tuple[list[Posting], int]:
    """Exact id -> title+company+city fingerprint -> description hash per company.

    Keeps the earliest created copy. Returns (kept, removed_count).
    """
    def created_key(p: Posting):
        return p.created or datetime.max

    ordered = sorted(postings, key=created_key)
    seen_ids: set[str] = set()
    seen_fp: set[tuple] = set()
    seen_text: set[tuple] = set()
    kept: list[Posting] = []
    for p in ordered:
        if p.id in seen_ids:
            continue
        seen_ids.add(p.id)
        fp = (" ".join(sorted(core_tokens(p.title))), norm_company(p.company), _city(p))
        desc = norm_text(p.description)[:200]
        th = (norm_company(p.company), hashlib.sha1(desc.encode()).hexdigest()) if len(desc) >= 60 else None
        if fp in seen_fp or (th and th in seen_text):
            continue
        seen_fp.add(fp)
        if th:
            seen_text.add(th)
        kept.append(p)
    return kept, len(postings) - len(kept)


def is_relevant(title: str, variants: list[str], exclude_terms: list[str]) -> bool:
    """Relevant if the title holds every core token of some variant and no excluded word."""
    toks = title_tokens(title)
    excl = {_stem(t) for e in exclude_terms for t in norm_text(e).split()}
    if toks & excl:
        return False
    for v in variants:
        core = core_tokens(v)
        if core and core <= toks:
            return True
    return False
