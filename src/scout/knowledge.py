"""Small, hand-curated reference data.

Used by the rule checks in intake (is this location searchable?), by the
broadening ladder (city -> state -> country), by the offline heuristics and
by the demo data source. It is not a labour-market product: it holds no
salaries or counts, only names and spellings.
"""
from __future__ import annotations

import re

# Adzuna's supported country endpoints and their local currency.
ADZUNA_COUNTRIES: dict[str, tuple[str, str]] = {
    "at": ("Austria", "EUR"), "au": ("Australia", "AUD"), "be": ("Belgium", "EUR"),
    "br": ("Brazil", "BRL"), "ca": ("Canada", "CAD"), "ch": ("Switzerland", "CHF"),
    "de": ("Germany", "EUR"), "es": ("Spain", "EUR"), "fr": ("France", "EUR"),
    "gb": ("United Kingdom", "GBP"), "in": ("India", "INR"), "it": ("Italy", "EUR"),
    "mx": ("Mexico", "MXN"), "nl": ("Netherlands", "EUR"), "nz": ("New Zealand", "NZD"),
    "pl": ("Poland", "PLN"), "sg": ("Singapore", "SGD"), "us": ("United States", "USD"),
    "za": ("South Africa", "ZAR"),
}

COUNTRY_ALIASES: dict[str, str] = {
    "india": "in", "usa": "us", "us": "us", "united states": "us", "america": "us",
    "uk": "gb", "united kingdom": "gb", "england": "gb", "britain": "gb", "great britain": "gb",
    "germany": "de", "france": "fr", "canada": "ca", "australia": "au", "singapore": "sg",
    "netherlands": "nl", "spain": "es", "italy": "it", "brazil": "br", "mexico": "mx",
    "poland": "pl", "new zealand": "nz", "south africa": "za", "austria": "at",
    "belgium": "be", "switzerland": "ch",
}

# Countries people ask about that Adzuna does not cover.
UNSUPPORTED_COUNTRIES = {
    "pakistan", "bangladesh", "nigeria", "kenya", "uae", "dubai", "united arab emirates",
    "saudi arabia", "japan", "china", "indonesia", "philippines", "vietnam", "egypt",
    "sri lanka", "nepal", "argentina", "chile", "ireland", "sweden", "norway", "russia",
}

# state/region -> (country, cities in it)
STATES: dict[str, tuple[str, list[str]]] = {
    # India
    "karnataka": ("in", ["Bangalore", "Mysore", "Mangalore"]),
    "maharashtra": ("in", ["Mumbai", "Pune", "Nagpur"]),
    "telangana": ("in", ["Hyderabad"]),
    "tamil nadu": ("in", ["Chennai", "Coimbatore"]),
    "delhi": ("in", ["Delhi", "New Delhi"]),
    "haryana": ("in", ["Gurgaon", "Gurugram"]),
    "uttar pradesh": ("in", ["Noida", "Lucknow"]),
    "west bengal": ("in", ["Kolkata"]),
    "gujarat": ("in", ["Ahmedabad", "Surat"]),
    "kerala": ("in", ["Kochi", "Trivandrum"]),
    # United States
    "texas": ("us", ["Austin", "Dallas", "Houston", "San Antonio", "Fort Worth", "Plano"]),
    "california": ("us", ["San Francisco", "Los Angeles", "San Jose", "San Diego", "Palo Alto"]),
    "new york": ("us", ["New York City", "Buffalo", "Rochester"]),
    "washington": ("us", ["Seattle", "Redmond", "Bellevue"]),
    "illinois": ("us", ["Chicago"]),
    "massachusetts": ("us", ["Boston", "Cambridge"]),
    "florida": ("us", ["Miami", "Orlando", "Tampa"]),
    "georgia": ("us", ["Atlanta"]),
    "colorado": ("us", ["Denver", "Boulder"]),
    "north carolina": ("us", ["Charlotte", "Raleigh"]),
    "arizona": ("us", ["Phoenix"]),
    "pennsylvania": ("us", ["Philadelphia", "Pittsburgh"]),
    # United Kingdom
    "greater london": ("gb", ["London"]),
    "scotland": ("gb", ["Edinburgh", "Glasgow"]),
    "greater manchester": ("gb", ["Manchester"]),
    # Others
    "ontario": ("ca", ["Toronto", "Ottawa"]),
    "new south wales": ("au", ["Sydney"]),
    "victoria": ("au", ["Melbourne"]),
    "bavaria": ("de", ["Munich"]),
    "berlin": ("de", ["Berlin"]),
}

CITY_ALIASES = {"bengaluru": "Bangalore", "nyc": "New York City", "gurugram": "Gurgaon", "bombay": "Mumbai", "sf": "San Francisco"}

# Cities that are also the name of a state: "New York" defaults to the city.
_CITY_INDEX: dict[str, tuple[str, str]] = {}
for _state, (_cc, _cities) in STATES.items():
    for _city in _cities:
        _CITY_INDEX[_city.lower()] = (_state, _cc)
for _extra, _cc in {"singapore": "sg", "amsterdam": "nl", "paris": "fr", "madrid": "es",
                    "milan": "it", "warsaw": "pl", "johannesburg": "za", "cape town": "za",
                    "auckland": "nz", "zurich": "ch", "vienna": "at", "brussels": "be",
                    "sao paulo": "br", "mexico city": "mx", "vancouver": "ca"}.items():
    _CITY_INDEX.setdefault(_extra, ("", _cc))

BIG_CITIES = {"bangalore", "mumbai", "delhi", "new delhi", "hyderabad", "pune", "chennai", "gurgaon",
              "noida", "london", "new york city", "san francisco", "seattle", "austin", "dallas",
              "houston", "chicago", "boston", "los angeles", "toronto", "sydney", "singapore",
              "berlin", "munich", "paris", "amsterdam", "atlanta", "denver"}


def canon_city(name: str) -> str:
    return CITY_ALIASES.get(name.lower().strip(), name.strip())


def lookup_location(text: str | None) -> dict:
    """Classify a location string.

    Returns {"name", "scope": city|state|country|unknown, "country", "state",
    "unsupported": bool}.
    """
    out = {"name": (text or "").strip(), "scope": "unknown", "country": None, "state": None, "unsupported": False}
    if not text or not text.strip():
        return out
    t = re.sub(r"\s+", " ", text.lower().strip().strip(".,"))
    # "Austin, TX" / "Pune, India" -> look at the parts
    parts = [p.strip() for p in re.split(r",", t) if p.strip()]
    country_hint = None
    for p in parts[1:]:
        if p in COUNTRY_ALIASES:
            country_hint = COUNTRY_ALIASES[p]
        if p in {"tx", "ca", "ny", "wa", "il", "ma"}:
            country_hint = "us"
    head = parts[0] if parts else t
    head = CITY_ALIASES.get(head, head).lower()

    if head in UNSUPPORTED_COUNTRIES or t in UNSUPPORTED_COUNTRIES:
        out.update(scope="country", unsupported=True)
        return out
    if head in COUNTRY_ALIASES:
        out.update(scope="country", country=COUNTRY_ALIASES[head], name=ADZUNA_COUNTRIES[COUNTRY_ALIASES[head]][0])
        return out
    if head in _CITY_INDEX:
        state, cc = _CITY_INDEX[head]
        out.update(scope="city", country=country_hint or cc, state=state or None, name=canon_city(head).title() if head.islower() else head)
        out["name"] = canon_city(parts[0]).title() if parts[0].islower() else canon_city(parts[0])
        return out
    if head in STATES:
        cc, _ = STATES[head]
        out.update(scope="state", country=country_hint or cc, state=head, name=head.title())
        return out
    out.update(country=country_hint)
    return out


def widen_location(where: str, country: str) -> tuple[str, str]:
    """One rung up the location ladder: city -> state -> whole country ('')."""
    info = lookup_location(where)
    if info["scope"] == "city" and info["state"]:
        return info["state"].title(), "state"
    return "", "country"


# --------------------------------------------------------------------------
# Role families: title variants, broader titles, excluded words, skill banks.
# --------------------------------------------------------------------------

ROLE_FAMILIES: dict[str, dict] = {
    "data analyst": {
        "match": ["data analyst", "analytics", "bi analyst", "business intelligence", "reporting analyst"],
        "variants": ["Data Analyst", "Business Intelligence Analyst", "Reporting Analyst"],
        "broader": ["Analytics", "Business Analyst"],
        "exclude": ["intern"],
        "skills": ["SQL", "Excel", "Python", "Power BI", "Tableau", "Statistics", "Data Visualization",
                   "R", "Looker", "Google Analytics", "PostgreSQL", "Communication", "ETL", "Snowflake",
                   "A/B Testing", "Pandas"],
        "popularity": 2.0,
    },
    "data scientist": {
        "match": ["data scientist", "machine learning", "ml engineer", "ai engineer"],
        "variants": ["Data Scientist", "Machine Learning Engineer", "Applied Scientist"],
        "broader": ["Data Science", "AI Engineer"],
        "exclude": [],
        "skills": ["Python", "Machine Learning", "SQL", "TensorFlow", "PyTorch", "Statistics", "Deep Learning",
                   "NLP", "Pandas", "Scikit-learn", "AWS", "Spark", "Docker", "LLMs"],
        "popularity": 0.7,
    },
    "software engineer": {
        "match": ["software", "developer", "backend", "frontend", "full stack", "fullstack", "sde", "programmer"],
        "variants": ["Software Engineer", "Software Developer", "Backend Engineer", "Full Stack Developer"],
        "broader": ["Developer", "Engineer"],
        "exclude": ["civil", "mechanical", "electrical", "sales"],
        "skills": ["Python", "Java", "JavaScript", "AWS", "SQL", "React", "Kubernetes", "Docker", "Git",
                   "TypeScript", "Node.js", "Go", "Microservices", "CI/CD", "PostgreSQL", "REST APIs", "C++"],
        "popularity": 1.6,
    },
    "civil engineer": {
        "match": ["civil", "structural", "site engineer"],
        "variants": ["Civil Engineer", "Structural Engineer", "Site Engineer"],
        "broader": ["Engineer", "Construction"],
        "exclude": ["software", "sales"],
        "skills": ["AutoCAD", "Civil 3D", "Project Management", "Structural Analysis", "STAAD Pro", "Revit",
                   "Construction Management", "Surveying", "MS Project", "Communication", "PE License"],
        "popularity": 0.5,
    },
    "mechanical engineer": {
        "match": ["mechanical", "design engineer", "manufacturing engineer"],
        "variants": ["Mechanical Engineer", "Design Engineer", "Manufacturing Engineer"],
        "broader": ["Engineer", "Manufacturing"],
        "exclude": ["software"],
        "skills": ["SolidWorks", "AutoCAD", "CATIA", "GD&T", "FEA", "Six Sigma", "Lean Manufacturing",
                   "ANSYS", "MATLAB", "Project Management", "Creo"],
        "popularity": 0.5,
    },
    "nurse": {
        "match": ["nurse", "rn", "nursing"],
        "variants": ["Registered Nurse", "Staff Nurse", "Nurse"],
        "broader": ["Healthcare"],
        "exclude": [],
        "skills": ["Patient Care", "BLS", "ACLS", "EMR", "Medication Administration", "Communication",
                   "Epic", "Critical Care", "Triage", "Wound Care"],
        "popularity": 1.2,
    },
    "product manager": {
        "match": ["product manager", "product owner"],
        "variants": ["Product Manager", "Product Owner", "Technical Product Manager"],
        "broader": ["Product"],
        "exclude": ["sales"],
        "skills": ["Product Strategy", "Agile", "Roadmapping", "SQL", "Stakeholder Management", "Jira",
                   "User Research", "A/B Testing", "Analytics", "Communication", "Scrum"],
        "popularity": 0.6,
    },
    "sales": {
        "match": ["sales", "account executive", "business development"],
        "variants": ["Sales Executive", "Account Executive", "Business Development Manager"],
        "broader": ["Sales"],
        "exclude": [],
        "skills": ["B2B Sales", "CRM", "Salesforce", "Negotiation", "Lead Generation", "Communication",
                   "Account Management", "Cold Calling", "HubSpot"],
        "popularity": 1.3,
    },
    "devops": {
        "match": ["devops", "site reliability", "sre", "platform engineer", "cloud engineer"],
        "variants": ["DevOps Engineer", "Site Reliability Engineer", "Cloud Engineer"],
        "broader": ["Infrastructure Engineer"],
        "exclude": [],
        "skills": ["AWS", "Kubernetes", "Docker", "Terraform", "CI/CD", "Linux", "Python", "Azure", "GCP",
                   "Ansible", "Jenkins", "Prometheus", "Bash"],
        "popularity": 0.6,
    },
}

GENERIC_SKILLS = ["Communication", "Microsoft Office", "Excel", "Teamwork", "Customer Service",
                  "Problem Solving", "Project Management", "Time Management"]
# Real but undifferentiating: counted in the stats, never recommended as a job ad's lead skill.
SOFT_SKILLS = {"Communication", "Teamwork", "Problem Solving", "Time Management", "Customer Service"}

# Single words that mean several different jobs.
AMBIGUOUS_ROLES: dict[str, list[str]] = {
    "engineer": ["Software", "Civil", "Mechanical", "Electrical"],
    "developer": ["Software", "Real estate / property", "Business"],
    "analyst": ["Data", "Business", "Financial"],
    "manager": ["Product", "Project", "Operations", "Sales"],
    "consultant": ["IT / technology", "Management", "Sales"],
    "designer": ["Product / UX", "Graphic", "Interior"],
    "architect": ["Software / solutions", "Building"],
    "technician": ["IT support", "Lab", "Maintenance"],
    "associate": ["Sales", "Finance", "Operations"],
    "executive": ["Sales", "Marketing", "Account"],
    "officer": ["Compliance", "Loan", "Police"],
    "scientist": ["Data", "Research / lab"],
}

DEFAULT_READING = {"engineer": "Software Engineer", "developer": "Software Developer", "analyst": "Data Analyst",
                   "manager": "Product Manager", "consultant": "IT Consultant", "designer": "Product Designer",
                   "architect": "Solutions Architect", "technician": "IT Support Technician",
                   "associate": "Sales Associate", "executive": "Sales Executive",
                   "officer": "Compliance Officer", "scientist": "Data Scientist"}

SENIORITY_WORDS = {"intern", "internship", "trainee", "junior", "jr", "entry", "graduate", "associate", "mid",
                   "senior", "sr", "lead", "principal", "staff", "head", "chief", "ii", "iii", "iv", "i"}

NICHE_HINTS = {"underwater", "sommelier", "taxidermist", "glassblower", "luthier", "falconer", "farrier",
               "actuary", "perfumer", "horologist", "cartographer", "embalmer", "ornithologist"}


def role_family(role: str | None) -> str | None:
    if not role:
        return None
    r = role.lower()
    best, best_len = None, 0
    for fam, spec in ROLE_FAMILIES.items():
        for m in spec["match"]:
            if re.search(rf"\b{re.escape(m)}\b", r) and len(m) > best_len:
                best, best_len = fam, len(m)
    return best


def is_ambiguous_role(role: str | None) -> bool:
    if not role:
        return False
    words = [w for w in re.findall(r"[a-z]+", role.lower()) if w not in SENIORITY_WORDS]
    return len(words) == 1 and words[0] in AMBIGUOUS_ROLES or (len(words) == 1 and words[0] + "s" in AMBIGUOUS_ROLES)


def ambiguous_root(role: str) -> str:
    words = [w for w in re.findall(r"[a-z]+", role.lower()) if w not in SENIORITY_WORDS]
    return words[0] if words else role.lower()
