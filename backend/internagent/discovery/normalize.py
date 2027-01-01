"""Pure functions that clean listings and derive the keys used for deduplication."""

from __future__ import annotations

import html
import re
from datetime import UTC, datetime
from html.parser import HTMLParser
from typing import NamedTuple
from urllib.parse import parse_qs, parse_qsl, urlencode, urlsplit, urlunsplit

_BLOCK = {"p", "div", "br", "li", "ul", "ol", "h1", "h2", "h3", "h4", "h5", "h6", "tr", "section", "table"}


class _Text(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.out: list[str] = []
        self.skip = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in ("script", "style", "template"):
            self.skip += 1
        elif tag == "li":
            self.out.append("\n- ")
        elif tag in _BLOCK:
            self.out.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if tag in ("script", "style", "template"):
            self.skip = max(0, self.skip - 1)
        elif tag in _BLOCK and tag != "li":
            self.out.append("\n")

    def handle_data(self, data: str) -> None:
        if not self.skip:
            self.out.append(data)


def html_to_text(raw: str) -> str:
    if "&lt;" in raw and "<" not in raw:  # Greenhouse double-escapes
        raw = html.unescape(raw)
    parser = _Text()
    parser.feed(raw)
    parser.close()
    text = "".join(parser.out).replace("\xa0", " ")
    text = re.sub(r"[ \t]+", " ", text)
    return re.sub(r"\n\s*\n+", "\n\n", re.sub(r" ?\n ?", "\n", text)).strip()


def company_key(name: str) -> str:
    key = re.sub(r"[^a-z0-9 ]+", " ", name.lower().replace("&", " and "))
    key = re.sub(r"\b(inc|llc|ltd|corp|corporation|co|company|plc|gmbh|the|holdings|group)\b", " ", key)
    return " ".join(key.split()) or name.lower().strip()


_SEASON = r"(?:spring|summer|fall|autumn|winter)"


def extract_terms(text: str) -> list[str]:
    """'Summer 2027', 'Fall 2026 / Spring 2027' -> canonical season-year strings."""
    found = []
    for m in re.finditer(rf"\b({_SEASON})\s*(?:\([^)]*\)\s*)?,?\s*(20\d\d)\b", text, re.I):
        found.append((m[1], m[2]))
    for m in re.finditer(rf"\b(20\d\d)\s+({_SEASON})\b(?!\s*,?\s*20\d\d)", text, re.I):
        found.append((m[2], m[1]))
    return list(dict.fromkeys(f"{'Fall' if s.lower() == 'autumn' else s.title()} {y}" for s, y in found))


def title_key(title: str) -> str:
    t = title.lower().replace("&", " and ")
    t = re.sub(rf"\b{_SEASON}\b|\b20\d\d\b", " ", t)
    t = re.sub(r"\bco-?op\b", "intern", t)
    t = re.sub(r"[^a-z0-9+#]+", " ", t)
    words = []
    for w in t.split():
        w = {
            "engineering": "engineer",
            "internship": "intern",
            "interns": "intern",
            "sw": "software",
            "swe": "software engineer",
            "dev": "developer",
            "ml": "machine learning",
        }.get(w, w)
        if w not in ("program", "the", "a", "an", "us", "usa", "student", "term", "position", "role"):
            words.append(w)
    return " ".join(sorted(set(" ".join(words).split())))


_NOT_INTERN = re.compile(
    r"\bintern(?:ship)?s?\s+(?:program|programs)?\s*(?:manager|coordinator|recruiter|lead|director)", re.I
)


def is_internship(title: str, keywords: list[str]) -> bool:
    if _NOT_INTERN.search(title):
        return False
    return any(re.search(rf"(?<!\w){re.escape(k)}s?(?!\w)", title, re.I) for k in keywords if k.strip())


_PAY = re.compile(
    r"(?:USD\s*|US)?[$£€]\s?\d[\d,]*(?:\.\d+)?\s?[kK]?(?:\s*(?:-|–|—|to)\s*(?:USD\s*)?[$£€]?\s?\d[\d,]*(?:\.\d+)?\s?[kK]?)?"
    r"\s*(?:USD|CAD)?\s*(?:/|per|an|a)\s*(?:hour|hr|month|week|year|annum)\b",
    re.I,
)


def extract_compensation(text: str) -> str | None:
    m = _PAY.search(text)
    return " ".join(m[0].split()) if m else None


def parse_when(value: object) -> datetime | None:
    """Accept epoch seconds/milliseconds or ISO strings."""
    try:
        if isinstance(value, int | float) and value > 0:
            return datetime.fromtimestamp(value / 1000 if value > 1e11 else value, UTC)
        if isinstance(value, str) and value:
            dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
            return dt if dt.tzinfo else dt.replace(tzinfo=UTC)
    except (ValueError, OverflowError, OSError):
        pass
    return None


class JobRef(NamedTuple):
    """A job URL resolved to its hosting platform."""

    platform: str
    board: str
    job_id: str

    @property
    def key(self) -> str:
        if self.platform == "workday":
            return f"workday:{self.board.split('/')[0]}:{self.job_id.rsplit('_', 1)[-1].lower()}"
        return f"{self.platform}:{self.job_id.lower()}"


_UUID = r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"


def parse_job_url(url: str) -> JobRef | None:
    parts = urlsplit(url)
    host, path, query = (parts.hostname or "").lower(), parts.path, parse_qs(parts.query)
    if host.endswith("greenhouse.io"):
        if m := re.match(r"/([\w-]+)/jobs/(\d+)", path):
            return JobRef("greenhouse", m[1], m[2])
        if path.startswith("/embed/job_app") and "token" in query:
            return JobRef("greenhouse", query.get("for", [""])[0], query["token"][0])
    if "gh_jid" in query and query["gh_jid"][0].isdigit():
        return JobRef("greenhouse", "", query["gh_jid"][0])
    if re.fullmatch(r"jobs(?:\.eu)?\.lever\.co", host) and (m := re.match(rf"/([^/]+)/({_UUID})", path, re.I)):
        return JobRef("lever", m[1], m[2])
    if host == "jobs.ashbyhq.com" and (m := re.match(rf"/([^/]+)/({_UUID})", path, re.I)):
        return JobRef("ashby", m[1], m[2])
    if host in ("jobs.smartrecruiters.com", "careers.smartrecruiters.com") and (m := re.match(r"/([^/]+)/(\d+)", path)):
        return JobRef("smartrecruiters", m[1], m[2])
    if m := re.match(r"([\w-]+)\.(wd\d+)\.myworkdayjobs\.com$", host):
        if p := re.match(r"(?:/[a-z]{2}-[A-Z]{2})?/([^/]+)(/job/.+?)(?:/apply.*)?$", path):
            return JobRef("workday", f"{m[1]}/{m[2]}/{p[1]}", p[2])
    return None


_TRACKING = re.compile(r"^(utm_\w+|ref|source|src|gh_src|lever-source.*|fbclid|gclid|trk|jobboardsource|embed)$", re.I)


def canonical_key(url: str) -> str:
    if ref := parse_job_url(url):
        return ref.key
    parts = urlsplit(url.strip())
    query = urlencode(sorted((k, v) for k, v in parse_qsl(parts.query) if not _TRACKING.match(k)))
    host = (parts.hostname or "").lower().removeprefix("www.")
    return (
        "url:"
        + urlunsplit(("", host, re.sub(r"/(apply|application)?/?$", "", parts.path), query, "")).lstrip("/")[:580]
    )


def locations_overlap(a: list[str], b: list[str]) -> bool:
    """True when two location lists could describe the same job. Empty means unknown."""
    if not a or not b:
        return True

    def norm(items: list[str]) -> set[str]:
        out = set()
        for item in items:
            city = re.split(r"[,(/-]", item.lower())[0].strip()
            out.add({"nyc": "new york", "new york city": "new york", "sf": "san francisco"}.get(city, city))
        return out

    return bool(norm(a) & norm(b))
