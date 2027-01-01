"""Finding employers from public lists, and reading their boards in the background."""

from datetime import timedelta

import httpx
import pytest
from sqlalchemy import func, select

from internagent.config import PlatformPolicy
from internagent.db.models import Event, Internship, Job, Source, utcnow
from internagent.db.session import session_scope
from internagent.discovery.employers import find_employers
from internagent.discovery.engine import run_source
from internagent.discovery.http import FetchError, NotFound, PoliteClient
from internagent.pipeline.scheduler import FOUND_BATCH, tick
from tests.conftest import add_job, get_job, set_config

UUID = "0b1e7c52-7d0a-4f0e-9c57-3f2c8a1d9e11"


def row(url, company="Acme", active=True, id_="1", title="Software Intern"):
    return {
        "id": id_,
        "url": url,
        "company_name": company,
        "active": active,
        "title": title,
        "locations": ["Austin, TX"],
    }


ROWS = [
    row("https://job-boards.greenhouse.io/acme/jobs/1", id_="1"),
    row("https://boards.greenhouse.io/Acme/jobs/2", id_="2"),  # the same board, written differently
    row(f"https://jobs.lever.co/old/{UUID}", "Old Co", active=False, id_="3"),
    row(f"https://jobs.ashbyhq.com/busy/{UUID}", "Busy", id_="4"),
    row(f"https://jobs.ashbyhq.com/busy/{UUID[:-1]}2", "Busy", id_="5"),
    row(f"https://jobs.ashbyhq.com/busy/{UUID[:-1]}3", "Busy", id_="6"),
    row("https://big.wd5.myworkdayjobs.com/en-US/External/job/Austin/Intern_R1", "Big", id_="7"),
    row("https://careers.somewhere.com/job/9", "No Board", id_="8"),
    {"broken": True},
]


def client(rows=ROWS, status=200):
    def reply(request):
        if "/dev/" not in request.url.path:
            return httpx.Response(404)
        return httpx.Response(status, json=rows)

    return PoliteClient(httpx.MockTransport(reply), backoff=0, max_retries=0)


@pytest.fixture
def finding(ready):
    def change(c):
        c.discovery.find_employers = True
        c.platforms["github"] = PlatformPolicy(requests_per_minute=120)

    set_config(change)


def found():
    with session_scope() as s:
        q = select(Source).where(Source.found, Source.platform != "github").order_by(Source.id)
        return [(x.platform, x.token, x.company) for x in s.scalars(q)]


async def test_boards_are_learned_from_links_busiest_first(finding):
    assert await find_employers(client()) == 4
    assert found()[0] == ("ashby", "busy", "Busy")
    assert set(found()) == {
        ("ashby", "busy", "Busy"),
        ("greenhouse", "acme", "Acme"),
        ("workday", "big/wd5/External", "Big"),
        ("lever", "old", "Old Co"),  # a filled role still reveals an employer that hires interns
    }
    assert await find_employers(client()) == 0, "running again adds nothing"
    with session_scope() as s:  # the internship list itself is read for listings; the new-grad list is not
        assert s.scalars(select(Source.token).where(Source.platform == "github")).all() == [
            "SimplifyJobs/Summer2027-Internships"
        ]


async def test_finding_does_not_hide_the_list_from_the_listing_reader(finding):
    """Both read the same file. A shared ETag would make the second one see "unchanged" and store nothing."""

    def reply(request):
        if request.headers.get("if-none-match") == "v1":
            return httpx.Response(304)
        return httpx.Response(200, json=ROWS[:1], headers={"etag": "v1"})

    c = PoliteClient(httpx.MockTransport(reply), backoff=0)
    await find_employers(c)
    with session_scope() as s:
        list_id = s.scalar(select(Source.id).where(Source.platform == "github"))
    assert (await run_source(list_id, c)).new == 1


async def test_a_capped_run_continues_next_time_even_if_the_list_is_unchanged(finding):
    rows = [row(f"https://job-boards.greenhouse.io/c{n}/jobs/{n}", f"C{n}", id_=str(n)) for n in range(5)]

    def reply(request):
        if request.headers.get("if-none-match") == "v1":
            return httpx.Response(304)
        return httpx.Response(200, json=rows, headers={"etag": "v1"})

    set_config(lambda c: setattr(c.discovery, "max_new_per_run", 2))
    c = PoliteClient(httpx.MockTransport(reply), backoff=0)
    with session_scope() as s:
        src = Source(platform="github", token="a/b", options={})
        s.add(src)
        s.flush()
        id_ = src.id
    for _ in range(3):
        await run_source(id_, c)
    with session_scope() as s:
        assert s.scalar(select(func.count()).select_from(Internship)) == 5


async def test_one_broken_list_does_not_stop_the_other_but_total_failure_is_retried(finding):
    def reply(request):
        if "New-Grad" in request.url.path:
            return httpx.Response(500)
        return httpx.Response(200, json=ROWS)

    assert await find_employers(PoliteClient(httpx.MockTransport(reply), backoff=0, max_retries=0)) == 4
    with pytest.raises(FetchError) as e:
        await find_employers(client(status=500))
    assert e.value.retryable


async def test_switched_off_means_nothing_is_read(ready):
    assert await find_employers(client()) == 0 and found() == []


async def test_dead_boards_are_dropped_quietly(finding):
    with session_scope() as s:
        gone = Source(platform="lever", token="gone", found=True, options={})
        mine = Source(platform="lever", token="mine", options={})
        s.add_all([gone, mine])
        s.flush()
        ids = gone.id, mine.id
    c = PoliteClient(httpx.MockTransport(lambda r: httpx.Response(404)), backoff=0)
    for id_ in ids:
        with pytest.raises(NotFound):
            await run_source(id_, c)
    with session_scope() as s:
        assert not s.get(Source, ids[0]).enabled and s.get(Source, ids[1]).enabled
        messages = s.scalars(select(Event.message).where(Event.kind == "discovery")).all()
        assert len(messages) == 1 and "mine" in messages[0], "only the applicant's own source is reported"


def jobs(kind="discover"):
    with session_scope() as s:
        return {j.payload.get("source_id"): j.priority for j in s.scalars(select(Job).where(Job.kind == kind))}


def test_background_boards_go_in_small_batches_behind_the_applicants_own(finding):
    with session_scope() as s:
        s.add_all([Source(platform="lever", token=f"t{n}", found=True, options={}) for n in range(200)])
        mine = Source(platform="lever", token="mine", options={})
        star = Source(platform="lever", token="star", found=True, watchlisted=True, options={})
        fresh = Source(
            platform="lever", token="fresh", found=True, options={}, last_run_at=utcnow() - timedelta(hours=3)
        )
        s.add_all([mine, star, fresh])
        s.flush()
        mine, star, fresh = mine.id, star.id, fresh.id
    for _ in range(3):
        tick()
    queued = jobs()
    assert len(queued) <= FOUND_BATCH + 2
    assert queued[star] < queued[mine] < min(p for i, p in queued.items() if i not in (mine, star))
    assert fresh not in queued, "checked today already"
    assert len(jobs("find")) == 1


def test_titles_that_name_a_wanted_role_are_scored_first(ready):
    """Scoring takes seconds per posting on a local model, so order matters with thousands of listings."""
    other = add_job(
        "http://x", status="discovered", canonical_key="1", title="Merchandising Intern", posted_at=utcnow()
    )
    old = utcnow() - timedelta(days=50)
    hit = add_job("http://x", status="discovered", canonical_key="2", title="Backend Intern", posted_at=old)
    tick()
    with session_scope() as s:
        order = s.scalars(select(Job).where(Job.kind == "evaluate").order_by(Job.priority)).all()
        assert [j.payload["internship_id"] for j in order] == [hit, other]


@pytest.mark.parametrize(
    ("title", "status"), [("Merchandising Intern", "rejected"), ("Software Intern", "requires_review")]
)
async def test_unreadable_postings_are_kept_only_when_the_title_fits(ready, monkeypatch, title, status):
    from internagent.pipeline import stages

    async def nothing(*_):
        return True

    monkeypatch.setattr(stages, "enrich", nothing)
    job = add_job("http://x", status="discovered", description="", title=title)
    await stages.Stages(None, None, None).do_evaluate(job)
    assert get_job(job)[0].status == status


def test_switching_off_stops_background_checks(ready):
    with session_scope() as s:
        s.add(Source(platform="lever", token="t", found=True, options={}))
        s.add(Source(platform="github", token="a/b", found=True, options={}))
    tick()
    assert jobs() == {} and jobs("find") == {}
