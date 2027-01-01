"""Stage one: deterministic checks that reject clearly unsuitable roles before any inference.

Rules look only at mandatory text. Anything ambiguous passes through to stage two.
"""

from __future__ import annotations

import calendar
import re
from dataclasses import dataclass, field
from datetime import date
from typing import Any

from internagent.config import AppConfig
from internagent.db.models import Internship, utcnow
from internagent.discovery.normalize import company_key, parse_when
from internagent.profile.schema import ProfileData

_PREFERRED_HEAD = re.compile(
    r"\b(preferred|nice[- ]to[- ]haves?|bonus|desired|ideal(?:ly)?|pluses|extra credit|stand out|good to have)\b", re.I
)
_ANY_HEAD = re.compile(
    r"^(?:#+\s*)?(?:(?:basic|minimum|required|key|core|additional|preferred|your)\s+)?(?:qualifications?|requirements?|responsibilities|skills|"
    r"what (?:you|we)\b.*|who you are|about\b.*|benefits|compensation|perks|you (?:have|will|are|might|may)\b.*|must[- ]haves?|eligibility|"
    r"nice[- ]to[- ]haves?|bonus.*|preferred.*|(?:minimum|basic) (?:qualif|require|educat|criteri|eligib).*|equal opportunity.*|location|duration|how to apply)\s*:?$",
    re.I,
)
_INLINE_PREFERRED = re.compile(
    r"\b(is|are|would be|as)? ?a (?:strong |big |huge )?(?:plus|bonus)\b|\bpreferred\b|\bnice to have\b|\bideally\b",
    re.I,
)


def split_requirements(description: str) -> tuple[str, str]:
    """Return (mandatory text, preferred text)."""
    required: list[str] = []
    preferred: list[str] = []
    in_preferred = False
    for line in description.splitlines():
        bare = line.strip().strip("*-:• ").strip()
        if (
            bare
            and len(bare) < 80
            and not line.strip().startswith("-")
            and (_ANY_HEAD.match(bare) or line.rstrip().endswith(":"))
        ):
            in_preferred = bool(_PREFERRED_HEAD.search(bare))
        (preferred if in_preferred or _INLINE_PREFERRED.search(line) else required).append(line)
    return "\n".join(required), "\n".join(preferred)


_STATES = set(
    "AL AK AZ AR CA CO CT DE FL GA HI ID IL IN IA KS KY LA ME MD MA MI MN MS MO MT NE NV NH NJ NM NY NC ND OH OK OR PA "
    "RI SC SD TN TX UT VT VA WA WV WI WY DC".split()
)
_PROVINCES = set("ON BC QC AB MB SK NS NB NL PE".split())
_COUNTRY_NAMES = {
    "US": r"united states|u\.?s\.?a\.?|\bus\b|america|new york|nyc|san francisco|\bsf\b|seattle|chicago|boston|austin|los angeles|"
    r"california|texas|washington|massachusetts|illinois|florida|georgia|colorado|virginia|pennsylvania",
    "CA": r"canada|toronto|vancouver|montreal|ontario|british columbia|quebec|waterloo",
    "GB": r"united kingdom|\buk\b|england|scotland|london|cambridge, uk|manchester",
    "IN": r"india|bangalore|bengaluru|hyderabad|mumbai|pune|delhi|chennai|gurgaon|noida",
    "DE": r"germany|berlin|munich|münchen|hamburg|frankfurt",
    "FR": r"france|paris",
    "IE": r"ireland|dublin",
    "SG": r"singapore",
    "AU": r"australia|sydney|melbourne",
    "NL": r"netherlands|amsterdam",
    "CH": r"switzerland|zurich|zürich|geneva",
    "IL": r"israel|tel aviv|haifa",
    "JP": r"japan|tokyo",
    "CN": r"china|beijing|shanghai|shenzhen",
    "TW": r"taiwan|taipei|hsinchu",
    "KR": r"korea|seoul",
    "PL": r"poland|warsaw|krakow",
    "ES": r"spain|madrid|barcelona",
    "BR": r"brazil|são paulo|sao paulo",
    "MX": r"mexico(?! city, mo)",
    "SE": r"sweden|stockholm",
    "HK": r"hong kong",
    "AE": r"dubai|emirates",
    "AM": r"armenia|yerevan",
}


def country_code(text: str) -> str | None:
    """Map one location or country string to an ISO code when that is unambiguous."""
    text = text.strip()
    if text in _COUNTRY_NAMES and text not in _STATES:  # a bare "CA" could be either
        return text
    if codes := re.findall(r",\s*([A-Z]{2})\b", text):
        # "Toronto, ON, CA" ends with Canada; "San Diego, CA" is California.
        if codes[0] in _PROVINCES:
            return "CA"
        if codes[0] in _STATES and (len(codes) == 1 or codes[-1] == "US"):
            return "US"
    for code, pattern in _COUNTRY_NAMES.items():
        if re.search(pattern, text, re.I):
            return code
    return None


_MONTH_NAMES = {name.lower(): i for i, name in enumerate(calendar.month_name) if name}
_MONTH_NAMES |= {name.lower(): i for i, name in enumerate(calendar.month_abbr) if name}
_MONTH_RE = "|".join(sorted(_MONTH_NAMES, key=len, reverse=True))
_WHEN = rf"(?:(?:{_MONTH_RE})\.?,?\s+(?:of\s+)?20\d\d|(?:spring|summer|fall|autumn|winter)\s+(?:of\s+)?20\d\d|20\d\d)"


def _span(text: str) -> tuple[date, date]:
    """Widest date range a phrase could mean, so borderline applicants are never rejected."""
    year = int(re.search(r"20\d\d", text)[0])  # type: ignore[index]
    low = text.lower()
    for name, (a, b) in {
        "spring": (1, 6),
        "summer": (5, 9),
        "fall": (8, 12),
        "autumn": (8, 12),
        "winter": (1, 12),
    }.items():
        if name in low:
            return date(year, a, 1), date(year, b, calendar.monthrange(year, b)[1])
    if m := re.search(rf"\b({_MONTH_RE})\b", low):
        month = _MONTH_NAMES[m[1]]
        return date(year, month, 1), date(year, month, calendar.monthrange(year, month)[1])
    return date(year, 1, 1), date(year, 12, 31)


def graduation_window(text: str) -> tuple[date | None, date | None] | None:
    for sentence in re.split(r"(?<=[.;!?])\s+|\n", text):
        if not re.search(r"\bgraduat(?:e|ing|ion)\b", sentence, re.I):
            continue
        if m := re.search(rf"({_WHEN})\s*(?:-|–|—|to|and|through|or)\s*({_WHEN})", sentence, re.I):
            return _span(m[1])[0], _span(m[2])[1]
        if m := re.search(
            rf"\b(?:no earlier than|after|on or after|or later than|from)\s+({_WHEN})|({_WHEN})\s+or (?:later|after|beyond)",
            sentence,
            re.I,
        ):
            return _span(m[1] or m[2])[0], None
        if m := re.search(
            rf"\b(?:by|before|no later than|prior to)\s+({_WHEN})|({_WHEN})\s+or (?:earlier|before|sooner)",
            sentence,
            re.I,
        ):
            return None, _span(m[1] or m[2])[1]
    return None


_LEVELS = {
    "phd": r"ph\.?\s?d\.?\b|doctoral|doctorate",
    "master": r"master(?:'|’)?s?\b|\bm\.?s\.?c?\b(?! (?:office|excel|word|teams))|\bmba\b|graduate (?:student|degree|program)",
    "bachelor": r"bachelor(?:'|’)?s?\b|\bb\.?s\.?c?\b|\bb\.?a\.?\b|undergrad(?:uate)?|sophomore|junior year|rising senior",
    "associate": r"associate(?:'|’)?s? degree",
    "high_school": r"high school",
}
_ANY_DEGREE = re.compile(
    r"\b(any degree|or (?:a )?related (?:level|degree program)|all (?:degree )?levels|university students?|college students?)\b",
    re.I,
)


def degree_levels(text: str) -> set[str]:
    return {
        lv
        for lv, p in _LEVELS.items()
        if re.search(p, re.sub(r"\bundergraduate\b", "undergrad", text, flags=re.I), re.I)
    }


_NO_SPONSOR = re.compile(
    r"(?:not|unable to|cannot|can't|won't|never|no)\b[^.\n]{0,60}\b(?:sponsor(?:ship)?|visas?)\b|without\b[^.\n]{0,50}\bsponsorship|"
    r"sponsorship\b[^.\n]{0,40}\b(?:not (?:available|offered|provided)|unavailable)",
    re.I,
)
_CITIZEN = re.compile(
    r"(?:must be|be|requires?|required)\b[^.\n]{0,40}\b(?:u\.?\s?s\.?|united states) citizen|(?:u\.?\s?s\.?|united states) citizenship[^.\n]{0,20}\brequired|"
    r"(?:u\.?\s?s\.?|united states) citizens? only",
    re.I,
)
_RESIDENT_OK = re.compile(
    r"permanent resident|green card|u\.?\s?s\.? persons?|lawful(?:ly)? (?:admitted|resident)", re.I
)
_CLEARANCE = re.compile(
    r"(active|current|existing|hold|possess)\b[^.\n]{0,40}\bclearance|clearance\b[^.\n]{0,20}\brequired|(obtain|eligib)[^.\n]{0,50}\bclearance",
    re.I,
)


@dataclass
class RuleResult:
    rejections: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    checks: list[dict[str, Any]] = field(default_factory=list)

    def check(self, name: str, ok: bool | None, detail: str, reject: str | None = None) -> None:
        self.checks.append(
            {"name": name, "status": "unknown" if ok is None else "met" if ok else "not_met", "detail": detail}
        )
        if ok is False and reject:
            self.rejections.append(reject)


def hourly_range(pay: str | None) -> tuple[float, float] | None:
    if not pay or not re.search(r"\b(?:hour|hr)\b|per-hour", pay, re.I):
        return None
    nums = [float(n.replace(",", "")) for n in re.findall(r"\d[\d,]*(?:\.\d+)?", pay)]
    return (min(nums), max(nums)) if nums else None


def _has_word(word: str, text: str) -> bool:
    """Whole words only, but "data engineering" also finds "Data Engineer", and "events" finds "Event"."""
    pattern = re.sub(r"(?<=engineer)ing$|(?<=\w\w\w)s$", "", re.escape(word.strip()), flags=re.I)
    pattern += "(?:ing|s)?" if pattern.lower().endswith("engineer") else "s?" if pattern else ""
    return bool(pattern) and re.search(rf"(?<!\w){pattern}(?!\w)", text, re.I) is not None


def title_matches(title: str, profile: ProfileData) -> bool:
    words = profile.preferences.role_keywords
    return not words or any(_has_word(k, title) for k in words)


def apply_rules(job: Internship, profile: ProfileData, config: AppConfig) -> RuleResult:
    r = RuleResult()
    prefs, work = profile.preferences, profile.work_authorization
    required, _ = split_requirements(job.description)
    extra = job.extra or {}
    now = utcnow()

    if any(company_key(c) == job.company_key for c in prefs.excluded_companies):
        r.check("company", False, job.company, f"{job.company} is on your exclusion list")
    for word in prefs.excluded_keywords:
        if _has_word(word, job.title):
            r.check("title", False, word, f"the title contains an excluded keyword: {word}")
    if job.posted_at and (age := (now - job.posted_at).days) > config.matching.max_age_days:
        r.check("age", False, f"posted {age} days ago", f"posted {age} days ago")
    if (deadline := parse_when(extra.get("deadline"))) and deadline < now:
        r.check("deadline", False, f"closed {deadline:%d %b %Y}", "the application deadline has passed")

    if prefs.terms and job.terms:
        ok = bool({t.lower() for t in prefs.terms} & {t.lower() for t in job.terms})
        r.check("term", ok, ", ".join(job.terms), f"runs in {', '.join(job.terms)}, which is not a term you chose")

    codes = {country_code(loc) for loc in job.locations} | ({extra["country"]} if extra.get("country") else set())
    wanted = {country_code(c) or c.upper() for c in prefs.countries}
    if wanted and codes and None not in codes:
        r.check(
            "country",
            bool(codes & wanted),
            ", ".join(sorted(c for c in codes if c)),
            f"located in {', '.join(job.locations[:3]) or 'another country'}, outside your chosen countries",
        )
    if job.remote and not prefs.remote_ok and len(job.locations) <= 1:
        r.check("remote", False, "remote only", "remote only, and you excluded remote roles")
    if prefs.locations and job.locations and not job.remote:
        near = any(_has_word(p.split(",")[0], loc) for p in prefs.locations for loc in job.locations)
        if near:
            r.check("location", True, job.locations[0])
        elif prefs.willing_to_relocate is False:
            r.check("location", False, job.locations[0], f"in {job.locations[0]}, and you chose not to relocate")
        else:
            r.check("location", None, "outside preferred locations")

    edu = profile.current_education
    if edu:
        sets = [degree_levels(job.title)]
        if extra.get("degrees"):
            sets.append(degree_levels(" ".join(extra["degrees"])))
        for sentence in re.split(r"(?<=[.;!?])\s+|\n", required):
            if re.search(
                r"\b(pursuing|enrolled|working toward|candidate|degree|student)\b", sentence, re.I
            ) and not _ANY_DEGREE.search(sentence):
                sets.append(degree_levels(sentence))
        for levels in filter(None, sets):
            if edu.degree_level in ("other", *levels):
                continue
            r.check("degree", False, "/".join(sorted(levels)), f"requires {' or '.join(sorted(levels))} level study")
            break
        else:
            if any(sets):
                r.check("degree", True, edu.degree_level)
        if edu.graduation and (window := graduation_window(required)):
            low, high = window
            ok = (low is None or edu.graduation >= low) and (high is None or edu.graduation <= high)
            text = f"{low:%b %Y}" if low else "any time"
            text += f" to {high:%b %Y}" if high else " or later"
            r.check("graduation", ok, text, f"wants graduation {text}; yours is {edu.graduation:%b %Y}")
        gpa = re.search(
            r"(?:minimum|min\.?|cumulative|at least a?)?\s*g\.?p\.?a\.?\D{0,25}?([2-4]\.\d{1,2})|([2-4]\.\d{1,2})\+?\s*(?:/\s*4(?:\.0)?)?\s*(?:or (?:higher|above)\s*)?(?:cumulative\s*)?gpa",
            required,
            re.I,
        )
        if gpa and edu.gpa is not None and edu.gpa_scale == 4.0:
            need = float(gpa[1] or gpa[2])
            r.check("gpa", edu.gpa >= need, f"minimum {need}", f"requires a {need} GPA; yours is {edu.gpa}")

    offer = str(extra.get("sponsorship", "")).lower()
    if work.needs_sponsorship_now or work.needs_sponsorship_future:
        if "does not offer" in offer or _NO_SPONSOR.search(required):
            r.check("sponsorship", False, "not offered", "does not sponsor visas, and you need sponsorship")
        elif "offers sponsorship" in offer:
            r.check("sponsorship", True, "offered")
        else:
            r.check("sponsorship", None, "not stated")
    if work.citizenships:
        citizen = any(country_code(c) == "US" for c in work.citizenships)
        resident = any(country_code(c) == "US" for c in work.permanent_resident_of)
        needs = "citizenship is required" in offer or bool(_CITIZEN.search(required))
        if needs and not citizen and not (resident and _RESIDENT_OK.search(required)):
            r.check("citizenship", False, "U.S. citizens only", "requires U.S. citizenship")
    if (m := _CLEARANCE.search(required)) and work.has_security_clearance is False and not m[2]:
        r.check("clearance", False, m[0][:60], "requires an active security clearance")

    pay = hourly_range(job.compensation)
    usd = "$" in (job.compensation or "") or "USD" in (job.compensation or "")
    if pay and usd and prefs.minimum_hourly_usd:
        r.check(
            "pay",
            pay[1] >= prefs.minimum_hourly_usd,
            job.compensation or "",
            f"pays at most ${pay[1]:g}/hour, below your minimum",
        )
    if prefs.role_keywords:
        hit = [k for k in prefs.role_keywords if _has_word(k, job.title)]
        if hit:
            r.check("role", True, ", ".join(hit))
        elif job.description and not any(_has_word(k, job.description) for k in prefs.role_keywords):
            r.check("role", False, job.title, "matches none of your role keywords")
        else:
            r.check("role", None, "keyword only in the description" if job.description else "not in the title")
    return r
