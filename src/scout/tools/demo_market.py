"""A deterministic, synthetic job market that mimics Adzuna's response shape.

Used only when no Adzuna key is configured, so the whole graph (tool calls,
dedupe, broadening, batching, salary quirks) can be exercised offline. Every
brief built on it says so in its run notes. It deliberately includes the
messiness of real data: syndicated duplicates, predicted salaries, hourly and
monthly pay, missing salaries, recruiters, and spelling variants of skills.
"""
from __future__ import annotations

import hashlib
import random
import re
from datetime import datetime, timedelta, timezone

from ..knowledge import (
    ADZUNA_COUNTRIES, BIG_CITIES, GENERIC_SKILLS, NICHE_HINTS, ROLE_FAMILIES, STATES,
    lookup_location, role_family,
)

_COMPANIES = {
    "in": ["Infosys", "Tata Consultancy Services", "Wipro Ltd", "Flipkart", "Swiggy", "Accenture India",
           "Deloitte India", "HCL Technologies", "Razorpay", "PhonePe", "Zomato", "Myntra", "Freshworks",
           "Mu Sigma", "Fractal Analytics", "Tiger Analytics", "LatentView Analytics", "Amazon Development Centre",
           "Walmart Global Tech", "Goldman Sachs", "JP Morgan Chase", "ABC Staffing Solutions",
           "Quess Corp Recruitment", "TeamLease Staffing", "Meesho", "CRED", "Zeta", "Paytm", "Ola", "Dream11",
           "Unacademy", "Byju's", "ICICI Bank", "HDFC Bank", "Siemens Healthineers", "Bosch Global Software",
           "Capgemini", "Cognizant", "Tech Mahindra", "L&T Technology Services"],
    "us": ["Amazon", "Dell Technologies", "Oracle", "Tesla", "AT&T", "Texas Instruments", "USAA",
           "H-E-B", "Charles Schwab", "Indeed", "Apple", "Google", "Meta", "IBM", "Accenture",
           "Deloitte", "Robert Half Staffing", "TEKsystems Recruiting", "Insight Global Staffing",
           "Kforce Consulting", "Jacobs Engineering", "AECOM", "Kimley-Horn", "Fluor Corporation",
           "Lockheed Martin", "Raytheon", "Southwest Airlines", "American Airlines", "ExxonMobil",
           "Chevron", "Baylor Scott & White", "HCA Healthcare", "Walmart", "Capital One", "JPMorgan Chase",
           "Salesforce", "Microsoft", "Bechtel", "Halff Associates", "Freese and Nichols"],
    "gb": ["Barclays", "HSBC", "BT Group", "Deliveroo", "Monzo", "Revolut", "Ocado Technology", "Sky",
           "BBC", "Hays Recruitment", "Reed Staffing", "Arup", "Atkins", "Balfour Beatty", "AstraZeneca",
           "GSK", "Rolls-Royce", "BAE Systems", "Tesco", "Sainsbury's", "Lloyds Banking Group", "NHS Trust"],
}
_DEFAULT_COMPANIES = ["Northwind Labs", "Contoso Group", "Globex", "Initech", "Umbrella Health", "Stark Industries",
                      "Wayne Enterprises", "Acme Corp", "Hooli", "Vandelay Industries", "Prime Talent Recruitment",
                      "Soylent Systems", "Cyberdyne", "Tyrell Corp", "Massive Dynamic", "Aperture Science"]

# Spelling variants: the demo writes skills the way real postings do.
_VARIANTS = {
    "PostgreSQL": ["Postgres", "PostgreSQL", "postgresql"], "Power BI": ["Power BI", "PowerBI", "MS Power BI"],
    "Excel": ["Excel", "MS Excel", "Advanced Excel"], "JavaScript": ["JavaScript", "JS", "Javascript"],
    "Node.js": ["Node.js", "NodeJS"], "React": ["React", "ReactJS", "React.js"], "Kubernetes": ["Kubernetes", "K8s"],
    "Machine Learning": ["Machine Learning", "ML"], "Data Visualization": ["data visualisation", "Data Visualization", "dashboards"],
    "CI/CD": ["CI/CD", "CICD"], "AWS": ["AWS", "Amazon Web Services"], "Scikit-learn": ["scikit-learn", "sklearn"],
    "Statistics": ["Statistics", "statistical analysis"], "A/B Testing": ["A/B testing", "experimentation"],
    "AutoCAD": ["AutoCAD", "Auto CAD"], "STAAD Pro": ["STAAD Pro", "STAAD.Pro"], "Communication": ["communication skills", "Communication"],
}

# Annual salary bands (local currency): (junior, mid, senior)
_PAY = {
    ("data analyst", "INR"): (450_000, 900_000, 1_800_000), ("data analyst", "USD"): (62_000, 82_000, 110_000),
    ("software engineer", "INR"): (700_000, 1_600_000, 3_200_000), ("software engineer", "USD"): (95_000, 130_000, 175_000),
    ("civil engineer", "INR"): (350_000, 650_000, 1_200_000), ("civil engineer", "USD"): (68_000, 88_000, 120_000),
    ("mechanical engineer", "USD"): (70_000, 90_000, 118_000), ("data scientist", "INR"): (900_000, 1_800_000, 3_500_000),
    ("data scientist", "USD"): (105_000, 140_000, 185_000), ("nurse", "USD"): (68_000, 82_000, 98_000),
    ("devops", "USD"): (100_000, 135_000, 170_000), ("devops", "INR"): (800_000, 1_700_000, 3_000_000),
    ("product manager", "USD"): (110_000, 145_000, 190_000), ("product manager", "INR"): (1_500_000, 2_800_000, 4_500_000),
}

_NOW = datetime(2026, 12, 13, 9, 0, tzinfo=timezone.utc)


def _seed(*parts: str) -> int:
    return int(hashlib.sha256("|".join(parts).encode()).hexdigest()[:12], 16)


def _family_for(what: str) -> str:
    fam = role_family(what)
    if fam:
        return fam
    words = set(re.findall(r"[a-z]+", what.lower()))
    if words & NICHE_HINTS:
        return "niche:" + " ".join(sorted(words))
    if {"engineer", "engineering"} & words:
        return "software engineer"
    if {"analyst"} & words:
        return "data analyst"
    return "generic:" + " ".join(sorted(words))


def _location_weight(where: str, country: str) -> tuple[float, list[str]]:
    """Return (size multiplier, the cities the pool spreads across)."""
    if not where:
        cities = [c for st, (cc, cs) in STATES.items() if cc == country for c in cs] or ["Capital City"]
        return 4.0, cities
    info = lookup_location(where)
    if info["scope"] == "state":
        return 2.2, STATES[info["state"]][1]
    if info["scope"] == "city":
        return (1.0 if info["name"].lower() in BIG_CITIES else 0.35), [info["name"]]
    return 0.08, [where.title()]


def _pool(fam: str, where: str, country: str) -> list[dict]:
    """The full synthetic market for one role family in one place."""
    rng = random.Random(_seed(fam, where.lower(), country))
    spec = ROLE_FAMILIES.get(fam)
    weight, cities = _location_weight(where, country)
    if spec:
        base = 110 * spec["popularity"]
        titles = spec["variants"] + [spec["variants"][0]] * 3
        skills = spec["skills"]
    elif fam.startswith("niche:"):
        base = 9
        name = fam.split(":", 1)[1].title()
        titles = [name, f"Senior {name}", f"{name} Specialist"]
        skills = GENERIC_SKILLS
    else:
        base = 45
        name = fam.split(":", 1)[1].title() or "Associate"
        titles = [name, f"{name} Specialist", f"Senior {name}"]
        skills = GENERIC_SKILLS
    size = max(int(base * weight * rng.uniform(0.85, 1.15)), 3)
    currency = ADZUNA_COUNTRIES.get(country, ("", "USD"))[1]
    pay = _PAY.get((fam, currency)) or _PAY.get((fam, "USD"))
    if pay and currency not in ("USD", "INR"):
        pay = tuple(p * 0.75 for p in _PAY.get((fam, "USD"), (50_000, 65_000, 85_000)))
    if not pay:
        pay = (300_000, 600_000, 1_100_000) if currency == "INR" else (45_000, 60_000, 80_000)
    companies = _COMPANIES.get(country, _DEFAULT_COMPANIES)
    disclose_rate = {"in": 0.32, "us": 0.55, "gb": 0.7}.get(country, 0.45)

    pool = []
    for i in range(size):
        r = rng.random()
        level = "senior" if r < 0.28 else "junior" if r < 0.5 else "mid"
        base_title = rng.choice(titles)
        title = {"senior": f"Senior {base_title}", "junior": f"Junior {base_title}"}.get(level, base_title)
        if rng.random() < 0.06 and spec:
            title = f"{base_title} - {rng.choice(['Contract', 'Remote', 'Immediate Joiner'])}"
        company = rng.choice(companies[:6] if rng.random() < 0.25 else companies)
        city = rng.choice(cities)
        age = int(rng.triangular(0, 120, 4))
        picked = rng.sample(skills, k=min(len(skills), rng.randint(3, 7)))
        mentions = [rng.choice(_VARIANTS.get(s, [s])) for s in picked]
        mode = rng.choices(["remote", "hybrid", "on-site", ""], weights=[0.12, 0.3, 0.4, 0.18])[0]
        lo = hi = None
        predicted = False
        pay_text = ""
        annual = {"junior": pay[0], "mid": pay[1], "senior": pay[2]}[level] * rng.uniform(0.8, 1.25)
        roll = rng.random()
        if roll < disclose_rate:
            fmt = rng.random()
            if currency == "USD" and fmt < 0.15:  # hourly contract roles
                hr = annual / 2080
                lo, hi = round(hr * 0.95), round(hr * 1.05)
                pay_text = f" Pay: ${lo}-${hi} per hour."
            elif currency == "INR" and fmt < 0.2:  # monthly stipend style
                mo = annual / 12
                lo, hi = round(mo * 0.9, -3), round(mo * 1.1, -3)
                pay_text = f" Salary: INR {lo:,.0f} - {hi:,.0f} per month."
            else:
                lo, hi = round(annual * 0.88, -3), round(annual * 1.12, -3)
                if rng.random() < 0.6:
                    pay_text = rng.choice([" Competitive salary per annum.", " CTC as per industry standards, paid annually.", " Annual salary plus bonus."])
        elif roll < disclose_rate + 0.25:  # Adzuna's own estimate
            lo, hi = round(annual * 0.9, -3), round(annual * 1.1, -3)
            predicted = True
        if rng.random() < 0.01 and lo:  # a data-entry error the plausibility band should drop
            lo, hi = lo / 100, hi / 100
        desc = (f"{company} is hiring a {title} in {city}. You will work with {', '.join(mentions[:-1])} and {mentions[-1]} "
                f"to deliver results for our {rng.choice(['clients', 'product teams', 'business', 'customers'])}. "
                f"{'This is a ' + mode + ' role. ' if mode else ''}"
                f"{rng.choice(['Strong ownership and curiosity expected.', 'Great culture, learning budget and health cover.', 'Immediate joiners preferred.', 'Visa sponsorship not available.'])}"
                f"{pay_text}")
        pid = str(4_000_000_000 + _seed(fam, where.lower(), country, str(i)) % 900_000_000)
        pool.append({
            "id": pid, "title": title, "company": {"display_name": company},
            "location": {"display_name": f"{city}, {ADZUNA_COUNTRIES.get(country, ('',))[0]}", "area": [ADZUNA_COUNTRIES.get(country, ('',))[0], city]},
            "created": (_NOW - timedelta(days=age, hours=rng.randint(0, 23))).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "salary_min": lo, "salary_max": hi, "salary_is_predicted": "1" if predicted else "0",
            "description": desc, "contract_time": rng.choice(["full_time", "full_time", "part_time", None]),
            "contract_type": rng.choice(["permanent", "permanent", "contract", None]),
            "category": {"label": "IT Jobs" if spec and fam != "nurse" else "Other/General Jobs"},
            "redirect_url": None, "_age": age,
        })
        # Syndicated copy: same job, new id, re-posted a day later by a job board.
        if rng.random() < 0.08:
            dup = dict(pool[-1])
            dup["id"] = str(int(pid) + 7)
            dup["created"] = (_NOW - timedelta(days=max(age - 1, 0))).strftime("%Y-%m-%dT%H:%M:%SZ")
            dup["_age"] = max(age - 1, 0)
            pool.append(dup)
    return pool


def _matches(title: str, what: str) -> bool:
    words = [w for w in re.findall(r"[a-z]+", what.lower()) if w not in {"senior", "junior", "lead", "sr", "jr"}]
    t = title.lower()
    return all(re.search(rf"\b{re.escape(w)}", t) for w in words) if words else True


def search(what: str, where: str, country: str, page: int = 1, max_days_old: int = 30,
           what_exclude: str | None = None, results_per_page: int = 50) -> dict:
    """Return an Adzuna-shaped response: {"count": int, "results": [...]}."""
    fam = _family_for(what)
    pool = _pool(fam, where or "", country)
    excl = set(re.findall(r"[a-z]+", (what_exclude or "").lower()))
    hits = [p for p in pool if p["_age"] <= max_days_old and _matches(p["title"], what)
            and not (excl & set(re.findall(r"[a-z]+", p["title"].lower())))]
    # Broad keyword searches also return loosely related jobs, as Adzuna does.
    if len(what.split()) == 1 and fam in ROLE_FAMILIES:
        hits = [p for p in pool if p["_age"] <= max_days_old]
    hits.sort(key=lambda p: p["_age"])
    start = (page - 1) * results_per_page
    results = [{k: v for k, v in p.items() if k != "_age"} for p in hits[start:start + results_per_page]]
    return {"count": len(hits), "results": results}
