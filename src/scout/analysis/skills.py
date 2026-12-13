"""Skill normalisation: alias table -> fuzzy merge -> count once per posting."""
from __future__ import annotations

import json
import os
import re
import threading
from collections import Counter, defaultdict
from pathlib import Path

from rapidfuzz import fuzz

from ..config import DATA_DIR, SKILL_FUZZY_THRESHOLD
from ..schemas import SkillCount

_ALIAS_FILE = Path(__file__).with_name("aliases.json")
_LEARNED_FILE = DATA_DIR / "learned_aliases.json"
_LEARNED_LOCK = threading.Lock()
# A learned canonical name: short, plain skill-like text (no markup, no sentences).
_SKILL_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 +#./&-]{0,39}$")


def _read_learned() -> dict[str, str]:
    try:
        data = json.loads(_LEARNED_FILE.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    return data if isinstance(data, dict) else {}


def load_aliases() -> dict[str, str]:
    builtin = json.loads(_ALIAS_FILE.read_text(encoding="utf-8"))
    return {**_read_learned(), **builtin}  # the curated table always wins over learned entries


def save_learned(merges: dict[str, str]) -> None:
    """Persist LLM-proposed merges so later runs map them without an LLM call."""
    # The merges come from an LLM that read untrusted posting text: keep only plain names.
    clean = {normalise(k): v.strip() for k, v in merges.items()
             if k and v and len(k) <= 60 and _SKILL_NAME.match(v.strip())}
    if not clean:
        return
    with _LEARNED_LOCK:  # parallel runs share one file: read-modify-write under a lock, atomic replace
        current = _read_learned()
        current.update(clean)
        tmp = _LEARNED_FILE.with_suffix(f".{os.getpid()}.tmp")
        tmp.write_text(json.dumps(current, indent=2, sort_keys=True), encoding="utf-8")
        os.replace(tmp, _LEARNED_FILE)


def normalise(skill: str) -> str:
    """Lowercase, drop punctuation (keeping + # / .) and version numbers."""
    s = skill.lower().strip()
    s = re.sub(r"\(.*?\)", " ", s)
    s = re.sub(r"\b(v?\d+(\.\d+)*)\b(?!\+)", " ", s) if not re.fullmatch(r"[a-z]?\d+", s) else s
    s = re.sub(r"[^a-z0-9+#/. ]", " ", s)
    s = s.replace(" .", " ").strip(" .")
    return re.sub(r"\s+", " ", s).strip()


def canonical(skill: str, aliases: dict[str, str]) -> tuple[str, bool]:
    """Return (canonical name, was_known)."""
    n = normalise(skill)
    if not n:
        return "", False
    if n in aliases:
        return aliases[n], True
    compact = n.replace(" ", "")
    if compact in aliases:
        return aliases[compact], True
    return skill.strip(), False


def fuzzy_merge(names: list[str], threshold: int = SKILL_FUZZY_THRESHOLD) -> dict[str, str]:
    """Map near-duplicate names onto the most frequent spelling."""
    freq = Counter(names)
    ordered = [n for n, _ in freq.most_common()]
    mapping: dict[str, str] = {}
    reps: list[str] = []
    for name in ordered:
        target = next((r for r in reps if fuzz.token_sort_ratio(name.lower(), r.lower()) >= threshold), None)
        if target:
            mapping[name] = target
        else:
            reps.append(name)
            mapping[name] = name
    return mapping


def count_skills(per_posting: dict[str, list[str]], n_postings: int,
                 aliases: dict[str, str] | None = None) -> tuple[list[SkillCount], dict[str, int]]:
    """Count each skill once per posting and rank by share of postings.

    Returns (ranked skills, unknown-skill posting counts for LLM canonicalisation).
    """
    aliases = aliases if aliases is not None else load_aliases()
    canon_per_posting: dict[str, set[str]] = {}
    unknown: Counter = Counter()
    for pid, skills in per_posting.items():
        names = set()
        for s in skills:
            c, known = canonical(s, aliases)
            if c:
                names.add(c)
                if not known:
                    unknown[c] += 1
        canon_per_posting[pid] = names

    all_names = [n for names in canon_per_posting.values() for n in names]
    mapping = fuzzy_merge(all_names)
    ids_by_skill: dict[str, set[str]] = defaultdict(set)
    for pid, names in canon_per_posting.items():
        for n in names:
            ids_by_skill[mapping[n]].add(pid)

    denom = max(n_postings, 1)
    ranked = sorted(ids_by_skill.items(), key=lambda kv: (-len(kv[1]), kv[0]))
    out = [SkillCount(name=name, count=len(ids), share=round(len(ids) / denom, 3), posting_ids=sorted(ids)[:10])
           for name, ids in ranked]
    unknown_frequent = {k: v for k, v in unknown.items() if v >= 3}
    return out, unknown_frequent
