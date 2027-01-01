"""Source adapters against recorded response shapes, and merging."""

from datetime import timedelta

import httpx
import pytest
from sqlalchemy import func, select

from internagent.config import load_config
from internagent.db.models import Internship, Source, Status, utcnow
from internagent.db.session import session_scope
from internagent.discovery.adapters import ADAPTERS, FetchResult, Listing, source_from_url
from internagent.discovery.engine import merge, run_source
from internagent.discovery.http import FetchError, NotFound, PoliteClient, RobotsDisallowed
from internagent.discovery.normalize import (
    canonical_key,
    company_key,
    extract_compensation,
    extract_terms,
    html_to_text,
    is_internship,
    parse_job_url,
    title_key,
)
from tests.conftest import set_config


def client(handler, **kw):
    return PoliteClient(httpx.MockTransport(handler), backoff=0, **kw)


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("https://boards.greenhouse.io/acme", ("greenhouse", "acme")),
        ("https://job-boards.greenhouse.io/acme/jobs/123", ("greenhouse", "acme")),
        ("jobs.lever.co/acme", ("lever", "acme")),
        ("https://jobs.ashbyhq.com/acme", ("ashby", "acme")),
        ("https://careers.smartrecruiters.com/Acme", ("smartrecruiters", "Acme")),
        ("https://acme.wd5.myworkdayjobs.com/en-US/External", ("workday", "acme/wd5/External")),
        ("https://github.com/someone/internships", ("github", "someone/internships")),
        ("someone/internships", ("github", "someone/internships")),
        ("https://acme.com/careers", ("career_page", "https://acme.com/careers")),
    ],
)
def test_source_from_url(url, expected):
    assert source_from_url(url) == expected


@pytest.mark.parametrize(
    ("title", "yes"),
    [
        ("Software Engineering Intern", True),
        ("Data Science Internship - Summer 2027", True),
        ("Software Engineer Co-op", True),
        ("Internal Tools Engineer", False),
        ("International Sales Manager", False),
        ("Internship Program Manager", False),
        ("Senior Engineer", False),
    ],
)
def test_is_internship(title, yes):
    with session_scope() as s:
        assert is_internship(title, load_config(s).discovery.title_keywords) is yes


def test_normalisation():
    assert company_key("Acme, Inc.") == company_key("ACME") == "acme"
    assert title_key("Software Engineer Intern (Summer 2027)") == title_key("Software Engineer Intern - Summer 2027")
    assert title_key("Data Intern") != title_key("Backend Intern")
    assert extract_terms("Intern, Summer 2027") == ["Summer 2027"]
    assert "$42" in extract_compensation("The pay is $42 - $50 per hour.")
    text = html_to_text("<p>One</p><ul><li>Two</li></ul><script>alert(1)</script>")
    assert "One" in text and "Two" in text and "alert" not in text
    a = "https://boards.greenhouse.io/acme/jobs/123?gh_src=x&utm_source=y"
    assert canonical_key(a) == canonical_key("https://job-boards.greenhouse.io/acme/jobs/123")
    assert parse_job_url("https://example.com/jobs/1") is None


async def test_greenhouse_adapter():
    def handler(request):
        assert request.url.path == "/v1/boards/acme/jobs"
        job = {
            "id": 7,
            "title": "Software Intern",
            "absolute_url": "https://boards.greenhouse.io/acme/jobs/7",
            "location": {"name": "Austin, TX"},
            "content": "&lt;p&gt;Use &lt;b&gt;Python&lt;/b&gt;&lt;/p&gt;",
            "updated_at": "2026-12-20T10:00:00-05:00",
            "first_published": "2026-12-19T10:00:00-05:00",
        }
        return httpx.Response(200, json={"jobs": [job]})

    [item] = (await ADAPTERS["greenhouse"].fetch("acme", client(handler), 6000)).listings
    assert item.title == "Software Intern" and item.locations == ["Austin, TX"]
    assert item.description == "Use Python" and item.posted_at.day == 19


async def test_lever_adapter():
    job = {
        "id": "11111111-2222-3333-4444-555555555555",
        "text": "Backend Intern",
        "hostedUrl": "https://jobs.lever.co/acme/11111111-2222-3333-4444-555555555555",
        "applyUrl": "https://jobs.lever.co/acme/11111111-2222-3333-4444-555555555555/apply",
        "categories": {"location": "Remote", "commitment": "Internship", "allLocations": ["Remote"]},
        "createdAt": 1798000000000,
        "descriptionPlain": "Work on APIs",
        "lists": [{"text": "Requirements", "content": "<li>Python</li>"}],
        "workplaceType": "remote",
    }
    [item] = (await ADAPTERS["lever"].fetch("acme", client(lambda r: httpx.Response(200, json=[job])), 6000)).listings
    assert item.remote and "Python" in item.description and item.posted_at


def listing(ext="1", title="Software Intern", url=None, **kw):
    kw = {"company": "Acme", "locations": ["Austin, TX"], "description": "Python work", "posted_at": utcnow()} | kw
    return Listing(external_id=ext, title=title, url=url or f"https://boards.greenhouse.io/acme/jobs/{ext}", **kw)


def source(s, platform="greenhouse", token="acme"):
    row = Source(platform=platform, token=token, company="Acme", options={})
    s.add(row)
    s.flush()
    return row


def test_merge_is_idempotent_and_filters():
    with session_scope() as s:
        src, cfg = source(s), load_config(s)
        old = listing("3", posted_at=utcnow() - timedelta(days=400))
        result = FetchResult([listing("1"), listing("1"), listing("2", "Staff Engineer"), old])
        first, second = merge(s, src, result, cfg), merge(s, src, result, cfg)
        assert (first.new, first.skipped) == (1, 2) and (second.new, second.updated) == (0, 2 - 1)
        assert s.scalar(select(func.count()).select_from(Internship)) == 1


def test_same_role_from_two_sources_is_one_internship():
    with session_scope() as s:
        cfg = load_config(s)
        board, repo = source(s), source(s, "github", "x/list")
        merge(s, board, FetchResult([listing("1")]), cfg)
        # Same link with tracking, then the same role through the company's own page.
        tracked = listing("a", url="https://boards.greenhouse.io/acme/jobs/1?utm_source=list")
        own = listing("b", "Software Intern (Summer 2027)", url="https://acme.com/careers/42", company="Acme Inc.")
        stats = merge(s, repo, FetchResult([tracked]), cfg)
        page = source(s, "career_page", "https://acme.com/careers")
        stats2 = merge(s, page, FetchResult([own]), cfg)
        assert stats.duplicates == 1 and stats2.duplicates == 1
        row = s.scalars(select(Internship)).one()
        assert len(row.sightings) == 3


def test_separate_requisitions_and_places_stay_separate():
    with session_scope() as s:
        src, cfg = source(s), load_config(s)
        merge(s, src, FetchResult([listing("1"), listing("2")]), cfg)
        page = source(s, "career_page", "https://acme.com/careers")
        merge(s, page, FetchResult([listing("x", url="https://acme.com/j/9", locations=["Berlin, Germany"])]), cfg)
        assert s.scalar(select(func.count()).select_from(Internship)) == 3


def test_closed_after_two_misses_and_reopened():
    with session_scope() as s:
        src, cfg = source(s), load_config(s)
        merge(s, src, FetchResult([listing("1"), listing("2")]), cfg)
        row = s.scalars(select(Internship).where(Internship.url.like("%/1"))).one()
        merge(s, src, FetchResult([], complete=False), cfg)  # partial results prove nothing
        merge(s, src, FetchResult([listing("2")]), cfg)
        assert row.status == Status.DISCOVERED
        assert merge(s, src, FetchResult([listing("2")]), cfg).closed == 1
        assert row.status == Status.CLOSED
        merge(s, src, FetchResult([listing("1"), listing("2")]), cfg)
        assert row.status == Status.DISCOVERED


def test_submitted_applications_are_never_closed_by_discovery():
    with session_scope() as s:
        src, cfg = source(s), load_config(s)
        merge(s, src, FetchResult([listing("1")]), cfg)
        row = s.scalars(select(Internship)).one()
        row.status = Status.SUBMITTED
        for _ in range(3):
            merge(s, src, FetchResult([]), cfg)
        assert row.status == Status.SUBMITTED


async def test_client_retries_backs_off_and_gives_up():
    calls = []

    def flaky(request):
        calls.append(1)
        return httpx.Response(503 if len(calls) < 3 else 200, json={"ok": True})

    assert await client(flaky).get_json("https://x.test/a", rpm=6000) == {"ok": True}
    assert len(calls) == 3
    with pytest.raises(FetchError) as err:
        await client(lambda r: httpx.Response(429), max_retries=1).get_json("https://x.test/a", rpm=6000)
    assert err.value.retryable
    with pytest.raises(NotFound):
        await client(lambda r: httpx.Response(404)).get_json("https://x.test/a", rpm=6000)


async def test_client_obeys_robots_and_rate():
    def handler(request):
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nDisallow: /private")
        return httpx.Response(200, text="ok")

    c = client(handler)
    assert (await c.request("GET", "https://x.test/careers", rpm=6000, robots=True)).text == "ok"
    with pytest.raises(RobotsDisallowed):
        await c.request("GET", "https://x.test/private/jobs", rpm=6000, robots=True)
    import time

    started = time.monotonic()
    for _ in range(3):
        await c.request("GET", "https://slow.test/", rpm=600)
    assert time.monotonic() - started >= 0.19  # 600 a minute is one every 0.1 s


async def test_a_failing_source_is_recorded():
    with session_scope() as s:
        id_ = source(s).id
    with pytest.raises(FetchError):
        await run_source(id_, client(lambda r: httpx.Response(403)))
    with session_scope() as s:
        row = s.get(Source, id_)
        assert row.failures == 1 and "403" in row.last_error


async def test_career_page_reads_structured_postings(portal):
    set_config(lambda c: setattr(c.discovery, "respect_robots", False))
    c = PoliteClient(respect_robots=False)
    found = await ADAPTERS["career_page"].fetch(f"{portal.url}/careers?platforms=greenhouse&jobs=1,2", c, 6000)
    await c.aclose()
    assert len(found.listings) == 2 and all(x.description for x in found.listings)
