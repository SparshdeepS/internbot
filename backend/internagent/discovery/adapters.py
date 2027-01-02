"""One adapter per listing source. Each knows its own API; nothing here scrapes blindly."""

from __future__ import annotations

import json
import re
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any, ClassVar
from urllib.parse import quote, urljoin, urlsplit

from internagent.discovery.http import FetchError, NotFound, PoliteClient, read_json
from internagent.discovery.normalize import JobRef, extract_terms, html_to_text, parse_job_url, parse_when


@dataclass
class Listing:
    external_id: str
    title: str
    url: str
    apply_url: str = ""
    company: str = ""
    locations: list[str] = field(default_factory=list)
    remote: bool = False
    description: str = ""
    compensation: str | None = None
    posted_at: datetime | None = None
    terms: list[str] = field(default_factory=list)
    is_intern: bool | None = None  # set when the source itself classifies the role
    extra: dict[str, Any] = field(default_factory=dict)


@dataclass
class FetchResult:
    listings: list[Listing]
    complete: bool = True  # False disables "missing means closed" detection for this run
    unchanged: bool = False


class Adapter(ABC):
    platform: ClassVar[str]

    @abstractmethod
    async def fetch(self, token: str, client: PoliteClient, rpm: int, company: str = "") -> FetchResult: ...

    async def detail(self, ref: JobRef, client: PoliteClient, rpm: int) -> Listing | None:
        """Fetch one posting. Raises NotFound when it is closed; None when unsupported."""
        return None


def _need(ref_or_token: str, pattern: str = r"[\w.\- %]+") -> str:
    if not re.fullmatch(pattern, ref_or_token):
        raise FetchError("invalid board identifier")
    return quote(ref_or_token)


class Greenhouse(Adapter):
    platform = "greenhouse"
    api = "https://boards-api.greenhouse.io/v1/boards"

    def _listing(self, job: dict[str, Any], token: str, company: str) -> Listing:
        url, job_id = job["absolute_url"], str(job["id"])
        ref = parse_job_url(url)
        # Employers often host the listing on their own site; the embed URL is Greenhouse's own form.
        hosted = ref is not None and ref.board and "greenhouse.io" in (urlsplit(url).hostname or "")
        location = (job.get("location") or {}).get("name") or ""
        deadline = job.get("application_deadline")
        return Listing(
            external_id=job_id,
            title=job["title"].strip(),
            url=url,
            apply_url=url if hosted else f"https://job-boards.greenhouse.io/embed/job_app?for={token}&token={job_id}",
            company=company or job.get("company_name") or token,
            locations=[p.strip() for p in re.split(r"[;|]| or ", location) if p.strip()],
            remote="remote" in location.lower(),
            description=html_to_text(job.get("content") or ""),
            posted_at=parse_when(job.get("first_published") or job.get("updated_at")),
            extra={"deadline": deadline} if deadline else {},
        )

    async def fetch(self, token: str, client: PoliteClient, rpm: int, company: str = "") -> FetchResult:
        data = await client.get_json(f"{self.api}/{_need(token)}/jobs?content=true", rpm=rpm)
        return FetchResult([self._listing(j, token, company) for j in data.get("jobs", [])])

    async def detail(self, ref: JobRef, client: PoliteClient, rpm: int) -> Listing | None:
        if not ref.board:
            return None
        job = await client.get_json(f"{self.api}/{_need(ref.board)}/jobs/{_need(ref.job_id)}", rpm=rpm)
        return self._listing(job, ref.board, "")


class Lever(Adapter):
    platform = "lever"
    api = "https://api.lever.co/v0/postings"

    def _listing(self, job: dict[str, Any], company: str) -> Listing:
        cats = job.get("categories") or {}
        sections = "\n".join(
            f"\n{s.get('text', '')}\n{html_to_text(s.get('content', ''))}" for s in job.get("lists") or []
        )
        pay = job.get("salaryRange") or {}
        return Listing(
            external_id=job["id"],
            title=job["text"].strip(),
            url=job["hostedUrl"],
            apply_url=job.get("applyUrl") or job["hostedUrl"] + "/apply",
            company=company,
            locations=cats.get("allLocations") or ([cats["location"]] if cats.get("location") else []),
            remote=job.get("workplaceType") == "remote",
            description="\n".join(filter(None, (job.get("descriptionPlain"), sections, job.get("additionalPlain")))),
            compensation=f"{pay.get('currency', '')} {pay['min']}-{pay['max']} {pay.get('interval', '')}".strip()
            if pay.get("min") and pay.get("max")
            else None,
            posted_at=parse_when(job.get("createdAt")),
            is_intern=True if "intern" in (cats.get("commitment") or "").lower().replace("internal", "") else None,
            extra={"country": job["country"]} if job.get("country") else {},
        )

    async def fetch(self, token: str, client: PoliteClient, rpm: int, company: str = "") -> FetchResult:
        data = await client.get_json(f"{self.api}/{_need(token)}?mode=json", rpm=rpm)
        if not isinstance(data, list):
            raise NotFound(f"Lever has no board named {token}")
        return FetchResult([self._listing(j, company or token) for j in data])

    async def detail(self, ref: JobRef, client: PoliteClient, rpm: int) -> Listing | None:
        job = await client.get_json(f"{self.api}/{_need(ref.board)}/{_need(ref.job_id)}?mode=json", rpm=rpm)
        return self._listing(job, ref.board)


class Ashby(Adapter):
    platform = "ashby"
    api = "https://api.ashbyhq.com/posting-api/job-board"

    async def fetch(self, token: str, client: PoliteClient, rpm: int, company: str = "") -> FetchResult:
        data = await client.get_json(f"{self.api}/{_need(token)}?includeCompensation=true", rpm=rpm)
        out = []
        for job in data.get("jobs", []):
            if job.get("isListed") is False:
                continue
            comp = job.get("compensation") or {}
            out.append(
                Listing(
                    external_id=job["id"],
                    title=job["title"].strip(),
                    url=job["jobUrl"],
                    apply_url=job.get("applyUrl") or job["jobUrl"] + "/application",
                    company=company or token,
                    locations=[
                        v
                        for v in [
                            job.get("location"),
                            *(s.get("location") for s in job.get("secondaryLocations") or []),
                        ]
                        if v
                    ],
                    remote=bool(job.get("isRemote")),
                    description=job.get("descriptionPlain") or "",
                    compensation=comp.get("compensationTierSummary") or None,
                    posted_at=parse_when(job.get("publishedAt")),
                    is_intern=True if job.get("employmentType") == "Intern" else None,
                )
            )
        return FetchResult(out)

    async def detail(self, ref: JobRef, client: PoliteClient, rpm: int) -> Listing | None:
        # Ashby's public API only serves whole boards.
        for item in (await self.fetch(ref.board, client, rpm)).listings:
            if item.external_id == ref.job_id:
                return item
        raise NotFound("posting is no longer on the board")


class SmartRecruiters(Adapter):
    platform = "smartrecruiters"
    api = "https://api.smartrecruiters.com/v1/companies"

    def _listing(self, job: dict[str, Any], company: str) -> Listing:
        loc, job_id = job.get("location") or {}, str(job["id"])
        owner = (job.get("company") or {}).get("identifier") or company
        url = f"https://jobs.smartrecruiters.com/{owner}/{job_id}"
        sections = ((job.get("jobAd") or {}).get("sections") or {}).values()
        place = ", ".join(v for v in (loc.get("city"), loc.get("region"), (loc.get("country") or "").upper()) if v)
        return Listing(
            external_id=job_id,
            title=job["name"].strip(),
            url=url,
            apply_url=job.get("applyUrl") or url,
            company=(job.get("company") or {}).get("name") or company,
            locations=[place] if place else [],
            remote=bool(loc.get("remote")),
            posted_at=parse_when(job.get("releasedDate")),
            description="\n\n".join(
                f"{s.get('title', '')}\n{html_to_text(s['text'])}" for s in sections if s.get("text")
            ),
            is_intern=True if "intern" in ((job.get("typeOfEmployment") or {}).get("label") or "").lower() else None,
        )

    async def fetch(self, token: str, client: PoliteClient, rpm: int, company: str = "") -> FetchResult:
        out: list[Listing] = []
        for page in range(20):
            data = await client.get_json(
                f"{self.api}/{_need(token)}/postings?q=intern&limit=100&offset={page * 100}", rpm=rpm
            )
            out += [self._listing(j, company or token) for j in data.get("content", [])]
            if len(out) >= data.get("totalFound", 0) or not data.get("content"):
                break
        return FetchResult(out, complete=False)  # keyword search, so absence proves nothing

    async def detail(self, ref: JobRef, client: PoliteClient, rpm: int) -> Listing | None:
        job = await client.get_json(f"{self.api}/{_need(ref.board)}/postings/{_need(ref.job_id)}", rpm=rpm)
        return self._listing(job, ref.board)


class Workday(Adapter):
    """Token format: tenant/wdN/site. Honours each tenant's robots.txt."""

    platform = "workday"

    def _base(self, token: str) -> tuple[str, str, str]:
        if not (m := re.fullmatch(r"([\w-]+)/(wd\d+)/([\w-]+)", token)):
            raise FetchError("Workday sources look like tenant/wd5/SiteName")
        origin = f"https://{m[1]}.{m[2]}.myworkdayjobs.com"
        return origin, m[3], f"{origin}/wday/cxs/{m[1]}/{m[3]}"

    @staticmethod
    def _posted(text: str) -> datetime | None:
        now = datetime.now(UTC)
        if "today" in text.lower():
            return now
        if "yesterday" in text.lower():
            return now - timedelta(days=1)
        m = re.search(r"(\d+)\+?\s+day", text, re.I)
        return now - timedelta(days=int(m[1])) if m else None

    async def fetch(self, token: str, client: PoliteClient, rpm: int, company: str = "") -> FetchResult:
        origin, site, api = self._base(token)
        out: list[Listing] = []
        total = 0
        for page in range(15):
            resp = await client.request(
                "POST",
                f"{api}/jobs",
                rpm=rpm,
                robots=True,
                json={"appliedFacets": {}, "limit": 20, "offset": page * 20, "searchText": "intern"},
            )
            data = read_json(resp) if resp else {}
            for job in data.get("jobPostings", []):
                path = job.get("externalPath")
                if not path:
                    continue
                url, loc = f"{origin}/{site}{path}", job.get("locationsText") or ""
                out.append(
                    Listing(
                        external_id=path.rsplit("_", 1)[-1],
                        title=(job.get("title") or "").strip(),
                        url=url,
                        apply_url=url,
                        company=company or token.split("/")[0],
                        posted_at=self._posted(job.get("postedOn") or ""),
                        locations=[loc] if loc and not re.match(r"\d+ Locations", loc) else [],
                        remote="remote" in loc.lower(),
                    )
                )
            total = total or data.get("total") or 0  # only the first page reports it
            if not data.get("jobPostings") or len(out) >= total:
                break
        return FetchResult(out, complete=False)  # relevance-ranked search, so absence proves nothing

    async def detail(self, ref: JobRef, client: PoliteClient, rpm: int) -> Listing | None:
        origin, site, api = self._base(ref.board)
        resp = await client.request("GET", api + quote(ref.job_id), rpm=rpm, robots=True)
        info = (read_json(resp) if resp else {}).get("jobPostingInfo") or {}
        if not info or info.get("canApply") is False:
            raise NotFound("posting is closed")
        url = f"{origin}/{site}{ref.job_id}"
        return Listing(
            external_id=ref.job_id.rsplit("_", 1)[-1],
            title=info.get("title") or "",
            url=url,
            apply_url=url,
            locations=[v for v in [info.get("location"), *(info.get("additionalLocations") or [])] if v],
            description=html_to_text(info.get("jobDescription") or ""),
            posted_at=parse_when(info.get("startDate")),
            remote="remote" in str(info.get("remoteType") or "").lower(),
        )


class GitHubRepo(Adapter):
    """Community lists that publish `.github/scripts/listings.json` (the Simplify/Pitt CSC format).

    Token: owner/repo or owner/repo@branch.
    """

    platform = "github"

    async def rows(
        self, token: str, client: PoliteClient, rpm: int, *, use_etag: bool = False
    ) -> list[dict[str, Any]] | None:
        """Every entry in the list, including filled ones. None when nothing changed since the last read."""
        if not (m := re.fullmatch(r"([\w.-]+/[\w.-]+?)(?:@([\w./-]+))?", token)):
            raise FetchError("GitHub sources look like owner/repo or owner/repo@branch")
        rows = None
        for branch in [m[2]] if m[2] else ["dev", "main", "master"]:
            url = f"https://raw.githubusercontent.com/{m[1]}/{branch}/.github/scripts/listings.json"
            try:
                rows = await client.get_json(url, rpm=rpm, use_etag=use_etag)
            except NotFound:
                continue
            if rows is None:
                return None
            break
        if not isinstance(rows, list):
            raise NotFound(f"{m[1]} has no .github/scripts/listings.json")
        return rows

    async def fetch(self, token: str, client: PoliteClient, rpm: int, company: str = "") -> FetchResult:
        rows = await self.rows(token, client, rpm, use_etag=True)
        if rows is None:
            return FetchResult([], complete=False, unchanged=True)
        out = []
        for row in rows:
            if not row.get("active") or row.get("is_visible") is False or not row.get("url"):
                continue
            locations = row.get("locations") or []
            out.append(
                Listing(
                    external_id=str(row["id"]),
                    title=row["title"].strip(),
                    url=row["url"],
                    company=row["company_name"].strip(),
                    locations=locations,
                    remote=any("remote" in v.lower() for v in locations),
                    posted_at=parse_when(row.get("date_posted")),
                    is_intern=True,
                    terms=[
                        t
                        for v in row.get("terms") or ([row["season"]] if row.get("season") else [])
                        for t in extract_terms(v)
                    ],
                    extra={k: row[k] for k in ("sponsorship", "degrees", "category") if row.get(k)},
                )
            )
        return FetchResult(out)


class CareerPage(Adapter):
    """Official career pages that embed schema.org JobPosting data. Token: page URL."""

    platform = "career_page"

    async def _postings(self, url: str, client: PoliteClient, rpm: int) -> tuple[list[dict[str, Any]], str]:
        resp = await client.request("GET", url, rpm=rpm, robots=True)
        text = resp.text if resp else ""
        found: list[dict[str, Any]] = []

        def walk(node: Any) -> None:
            if isinstance(node, list):
                for n in node:
                    walk(n)
            elif isinstance(node, dict):
                if "JobPosting" in (node.get("@type") or ""):
                    found.append(node)
                for v in node.values():
                    if isinstance(v, dict | list):
                        walk(v)

        for block in re.findall(r"<script[^>]+application/ld\+json[^>]*>(.*?)</script>", text, re.S | re.I):
            try:
                walk(json.loads(block))
            except ValueError:
                continue
        return found, text

    def _listing(self, job: dict[str, Any], page: str, company: str) -> Listing:
        places = job.get("jobLocation") or []
        locations = []
        for place in places if isinstance(places, list) else [places]:
            addr = place.get("address") if isinstance(place, dict) else None
            if isinstance(addr, dict):
                country = addr.get("addressCountry")
                country = country.get("name") if isinstance(country, dict) else country
                parts = [addr.get("addressLocality"), addr.get("addressRegion"), country]
                locations.append(", ".join(str(p) for p in parts if p))
        org, url = job.get("hiringOrganization"), urljoin(page, job.get("url") or page)
        kinds = job.get("employmentType") or []
        return Listing(
            external_id=url,
            title=html_to_text(job.get("title") or ""),
            url=url,
            company=company or (org.get("name") if isinstance(org, dict) else org) or urlsplit(page).hostname or "",
            locations=[v for v in locations if v],
            remote=job.get("jobLocationType") == "TELECOMMUTE",
            description=html_to_text(job.get("description") or ""),
            posted_at=parse_when(job.get("datePosted")),
            is_intern=True if "INTERN" in (kinds if isinstance(kinds, list) else [kinds]) else None,
            extra={"deadline": job["validThrough"]} if job.get("validThrough") else {},
        )

    async def fetch(self, token: str, client: PoliteClient, rpm: int, company: str = "") -> FetchResult:
        postings, text = await self._postings(token, client, rpm)
        if not postings:  # index page: follow links that look like individual internships on the same site
            host = urlsplit(token).netloc
            links = {
                urljoin(token, h)
                for h, label in re.findall(r"<a[^>]+href=[\"']([^\"'#]+)[\"'][^>]*>(.*?)</a>", text, re.S | re.I)
                if re.search(r"\b(intern|internship|co-?op)\b", html_to_text(label) + " " + h.replace("-", " "), re.I)
            }
            for link in sorted(u for u in links if urlsplit(u).netloc == host)[:40]:
                try:
                    postings += [
                        p | {"url": p.get("url") or link} for p in (await self._postings(link, client, rpm))[0]
                    ]
                except FetchError:
                    continue
        if not postings:
            raise FetchError("this page publishes no machine-readable JobPosting data")
        return FetchResult([self._listing(p, token, company) for p in postings if p.get("title")], complete=False)

    async def page(self, url: str, client: PoliteClient, rpm: int) -> Listing | None:
        """One posting. Falls back to the page's visible text when it has no structured data."""
        postings, raw = await self._postings(url, client, rpm)
        if len(postings) == 1:
            return self._listing(postings[0], url, "")
        text = html_to_text(raw)
        if len(text) > 600 and re.search(r"requirements|qualifications|responsibilities|you will", text, re.I):
            return Listing(external_id=url, title="", url=url, description=text[:20000])
        return None  # usually a page that needs JavaScript


ADAPTERS: dict[str, Adapter] = {
    a.platform: a for a in (Greenhouse(), Lever(), Ashby(), SmartRecruiters(), Workday(), GitHubRepo(), CareerPage())
}


def source_from_url(url: str) -> tuple[str, str]:
    """Turn whatever the applicant pastes into (platform, token)."""
    url = url.strip()
    if re.fullmatch(r"[\w-]+/[\w.-]+(@[\w./-]+)?", url):
        return "github", url
    if "://" not in url:
        url = "https://" + url
    parts = urlsplit(url)
    host, segs = (parts.hostname or "").lower(), [s for s in parts.path.split("/") if s]
    if ref := parse_job_url(url):
        if ref.board:
            return ref.platform, ref.board
    if host.endswith("greenhouse.io") and segs:
        return "greenhouse", segs[0]
    if host.endswith("lever.co") and segs:
        return "lever", segs[0]
    if host.endswith("ashbyhq.com") and segs:
        return "ashby", segs[0]
    if host.endswith("smartrecruiters.com") and segs:
        return "smartrecruiters", segs[0]
    if m := re.match(r"([\w-]+)\.(wd\d+)\.myworkdayjobs\.com$", host):
        site = [s for s in segs if not re.fullmatch(r"[a-z]{2}-[A-Z]{2}", s)]
        if site:
            return "workday", f"{m[1]}/{m[2]}/{site[0]}"
    if host == "github.com" and len(segs) >= 2:
        return "github", f"{segs[0]}/{segs[1]}"
    return "career_page", url
