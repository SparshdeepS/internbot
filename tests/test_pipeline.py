from __future__ import annotations

import asyncio
import os
import subprocess
import sys
import threading
import time
from datetime import timedelta
from pathlib import Path

import pytest
from sqlalchemy import func, select

from internagent.ai.providers import ProviderError
from internagent.ai.service import AIService
from internagent.automation.runner import Stopped, SubmitBlocked
from internagent.config import AgentState, Mode, load_config
from internagent.db.models import (
    Application,
    ApprovedAnswer,
    Event,
    Internship,
    Job,
    Source,
    Status,
    SubmitSlot,
    utcnow,
)
from internagent.db.session import session_scope
from internagent.events import InvalidTransition, transition
from internagent.pipeline import control, queue, review
from internagent.pipeline.scheduler import tick
from internagent.pipeline.worker import WorkerPool
from tests.conftest import FakeProvider, add_job, brain, get_job, set_config

MOCK = "http://127.0.0.1:1"


def count(model, *where):
    with session_scope() as s:
        return s.scalar(select(func.count()).select_from(model).where(*where))


def act(job_id, action):
    with session_scope() as s:
        review.act(s, s.get_one(Internship, job_id), action)


def applying(**kw) -> tuple[int, int]:
    """An internship that is one step away from submit."""
    job_id = add_job(MOCK, status="applying", **kw)
    with session_scope() as s:
        app = Application(internship_id=job_id, checkpoint={})
        s.add(app)
        s.flush()
        return job_id, app.id


async def until(check, pool: WorkerPool, seconds=20):
    """Run the pool until `check` is true."""
    task = asyncio.create_task(pool.run())
    try:
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            if check():
                return
            if task.done():
                task.result()
            await asyncio.sleep(0.1)
        with session_scope() as s:
            log = [e.message for e in s.scalars(select(Event).order_by(Event.id.desc()).limit(12))]
            jobs = [(j.kind, j.state, j.error) for j in s.scalars(select(Job))]
        pytest.fail(f"timed out\n{log}\n{jobs}")
    finally:
        pool.shutdown()
        await task


def pool(reply=brain, **kw):
    fake = FakeProvider(reply)
    p = WorkerPool(AIService([fake]), tick_seconds=0.3, poll_seconds=0.05, **kw)
    p.fake = fake
    return p


# --- queue -----------------------------------------------------------------------------------------


def test_same_key_is_queued_once_and_can_run_again_after_finishing():
    with session_scope() as s:
        first = queue.enqueue(s, "apply", {"internship_id": 1}, key="work:1")
        assert queue.enqueue(s, "apply", {"internship_id": 1}, key="work:1") is None
        job_id = first.id
    assert queue.claim("w", ["apply"]).id == job_id
    with session_scope() as s:
        assert queue.enqueue(s, "apply", {}, key="work:1") is None  # still running
    queue.finish(job_id)
    with session_scope() as s:
        assert queue.enqueue(s, "apply", {}, key="work:1")


def test_parallel_workers_never_claim_the_same_job():
    with session_scope() as s:
        for n in range(40):
            queue.enqueue(s, "evaluate", {"n": n})
    got, lock = [], threading.Lock()

    def work(name):
        while job := queue.claim(name, ["evaluate"]):
            with lock:
                got.append(job.id)

    threads = [threading.Thread(target=work, args=(f"w{i}",)) for i in range(4)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert len(got) == 40 == len(set(got))


def test_backoff_grows_then_gives_up():
    with session_scope() as s:
        job_id = queue.enqueue(s, "discover", {}, max_attempts=3).id
    waits = []
    for _ in range(2):
        with session_scope() as s:
            s.get(Job, job_id).run_at = utcnow()
        queue.claim("w", ["discover"])
        assert queue.retry_later(job_id, "boom")
        with session_scope() as s:
            waits.append((s.get(Job, job_id).run_at - utcnow()).total_seconds())
    assert waits[1] > waits[0] > 20
    with session_scope() as s:
        s.get(Job, job_id).run_at = utcnow()
    queue.claim("w", ["discover"])
    assert not queue.retry_later(job_id, "boom")
    assert count(Job, Job.state == "dead") == 1


def test_expired_lease_is_recovered_by_others_but_not_by_its_living_owner():
    with session_scope() as s:
        queue.enqueue(s, "discover", {})
    job = queue.claim("sleepy", ["discover"])
    with session_scope() as s:
        s.get(Job, job.id).lease_until = utcnow() - timedelta(seconds=5)
    assert queue.recover_expired("sleepy") == []
    assert [j.id for j in queue.recover_expired("other")] == [job.id]


def test_scheduler_tick_does_not_cancel_a_backoff(ready):
    job_id = add_job(MOCK)
    later = utcnow() + timedelta(hours=5)
    with session_scope() as s:
        queue.enqueue(s, "apply", {"internship_id": job_id}, key=f"work:{job_id}", run_at=later)
    tick()
    with session_scope() as s:
        assert s.scalar(select(Job.run_at).where(Job.kind == "apply")) == later
    with session_scope() as s:  # the applicant can
        queue.enqueue(s, "apply", {"internship_id": job_id}, key=f"work:{job_id}", expedite=True)
        assert s.scalar(select(Job.run_at).where(Job.kind == "apply")) <= utcnow()


# --- submit guards ---------------------------------------------------------------------------------


def test_marker_is_committed_and_only_granted_once(ready):
    _, app_id = applying()
    control.authorize_submit(app_id, MOCK)
    assert count(Application, Application.submit_started_at.is_not(None)) == 1
    with pytest.raises(SubmitBlocked, match="already started"):
        control.authorize_submit(app_id, MOCK)


def test_real_sites_are_refused_until_enabled(ready):
    _, app_id = applying()
    with pytest.raises(SubmitBlocked, match="switched off"):
        control.authorize_submit(app_id, "https://boards.greenhouse.io/acme/jobs/1")
    assert count(SubmitSlot) == 0
    with session_scope() as s:
        control.set_automation(s, fill=True, submit=True)
    control.authorize_submit(app_id, "https://boards.greenhouse.io/acme/jobs/1")


def test_the_switch_limits_the_agent_not_the_applicant(ready):
    """Fill only: a person may finish a real form in the visible window. Every other guard still applies."""
    real = "https://boards.greenhouse.io/acme/jobs/1"
    with session_scope() as s:
        config = load_config(s)
    assert not control.may_submit(real, config) and control.may_submit(MOCK, config)
    _, app_id = applying()
    set_config(lambda c: setattr(c, "agent_state", AgentState.STOPPED))
    with pytest.raises(Stopped):
        control.authorize_submit(app_id, real, assisted=True)
    set_config(lambda c: setattr(c, "agent_state", AgentState.PAUSED))
    control.authorize_submit(app_id, real, assisted=True)
    with pytest.raises(SubmitBlocked, match="already started"):
        control.authorize_submit(app_id, real, assisted=True)


def test_hosts_that_only_look_local_are_refused(ready):
    _, app_id = applying()
    for url in (
        "http://localhost.evil.com/x",
        "http://127.0.0.1.nip.io/",
        "http://evil.com/?localhost",
        "http://localhost@evil.com/",
    ):
        with pytest.raises(SubmitBlocked):
            control.authorize_submit(app_id, url)


@pytest.mark.parametrize("state", [AgentState.PAUSED, AgentState.STOPPED])
def test_no_submission_unless_running(ready, state):
    _, app_id = applying()
    set_config(lambda c: setattr(c, "agent_state", state))
    with pytest.raises(Stopped):
        control.authorize_submit(app_id, MOCK)


def test_daily_limit_and_released_slots(ready):
    set_config(lambda c: setattr(c.submission, "daily_limit", 3))
    apps = [applying(company=f"Firm{n} Labs", apply_url=f"{MOCK}/{n}", canonical_key=str(n))[1] for n in range(5)]
    for a in apps[:3]:
        control.authorize_submit(a, MOCK)
    with pytest.raises(control.Deferred, match="daily limit") as caught:
        control.authorize_submit(apps[3], MOCK)
    assert caught.value.until > utcnow()
    control.clear_submit_marker(apps[0])  # frees slot 1 while 2 and 3 stay taken
    control.authorize_submit(apps[3], MOCK)
    assert count(SubmitSlot) == 3


def test_parallel_submissions_respect_the_limit(ready):
    set_config(lambda c: setattr(c.submission, "daily_limit", 2))
    apps = [applying(company=f"Firm{n} Labs", canonical_key=str(n))[1] for n in range(6)]
    results = []

    def go(a):
        for _ in range(20):
            try:
                control.authorize_submit(a, MOCK)
                return results.append("ok")
            except control.Deferred as exc:
                if "daily" in str(exc):
                    return results.append("limit")
            except Exception:  # database busy
                time.sleep(0.05)

    threads = [threading.Thread(target=go, args=(a,)) for a in apps]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert sorted(results) == ["limit"] * 4 + ["ok"] * 2


def test_parallel_attempts_for_one_application_grant_one(ready):
    _, app_id = applying()
    results = []

    def go():
        try:
            control.authorize_submit(app_id, MOCK)
            results.append("ok")
        except (SubmitBlocked, control.Deferred):
            results.append("no")

    threads = [threading.Thread(target=go) for _ in range(8)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert sorted(results) == ["no"] * 7 + ["ok"]


def test_minimum_gap(ready):
    set_config(lambda c: setattr(c.submission, "min_seconds_between", 600))
    a, b = applying(company="A Labs", canonical_key="a")[1], applying(company="B Labs", canonical_key="b")[1]
    control.authorize_submit(a, MOCK)
    with pytest.raises(control.Deferred, match="between"):
        control.authorize_submit(b, MOCK)


def test_same_role_through_another_listing_is_blocked(ready):
    first, app1 = applying(company="Medlane", canonical_key="a")
    control.authorize_submit(app1, MOCK)
    with session_scope() as s:
        transition(s, s.get_one(Internship, first), Status.SUBMITTED)
    _, app2 = applying(company="Medlane, Inc.", canonical_key="b")
    with pytest.raises(SubmitBlocked, match="already have applied"):
        control.authorize_submit(app2, MOCK)


def test_illegal_transitions_raise(ready):
    job_id = add_job(MOCK, status="submitted")
    with session_scope() as s, pytest.raises(InvalidTransition):
        transition(s, s.get_one(Internship, job_id), Status.QUEUED)


# --- crash recovery with a real process and browser ------------------------------------------------


@pytest.mark.browser
@pytest.mark.parametrize(
    ("where", "after_crash", "final", "received"),
    [
        ("before", 0, "submitted", 1),
        ("between", 0, "submission_unconfirmed", 0),
        ("after", 1, "submission_unconfirmed", 1),
    ],
)
async def test_killed_process_never_causes_a_second_submission(portal, ready, where, after_crash, final, received):
    job_id = add_job(portal.url, "generic", company="Medlane")
    root = Path(__file__).parents[1]
    done = await asyncio.to_thread(
        subprocess.run,
        [sys.executable, "-m", "tests.crash_worker", where],
        cwd=root,
        env=os.environ.copy(),
        timeout=60,
        capture_output=True,
    )
    assert done.returncode == 9, done.stderr.decode()[-2000:]
    assert len(portal.submissions) == after_crash
    assert get_job(job_id)[0].status == "applying"
    with session_scope() as s:  # as if the lease ran out
        for j in s.scalars(select(Job).where(Job.state == "running")):
            j.lease_until = utcnow() - timedelta(seconds=1)
    await until(lambda: get_job(job_id)[0].status == final, pool())
    # Keep a fresh worker running for a while: nothing may be sent again.
    clock = time.monotonic()
    await until(lambda: time.monotonic() - clock > 2, pool())
    assert len(portal.submissions) == received
    assert get_job(job_id)[0].status == final


# --- whole workflow --------------------------------------------------------------------------------


@pytest.mark.browser
async def test_discovery_to_submission(portal, ready):
    with session_scope() as s:
        s.add(
            Source(
                platform="career_page", token=f"{portal.url}/careers?platforms=greenhouse,ashby&jobs=1,2,3", options={}
            )
        )

    def states():
        with session_scope() as s:
            return {(j.company, j.title): j.status for j in s.scalars(select(Internship))}

    p = pool()
    await until(
        lambda: (
            len(states()) == 6
            and not {"discovered", "evaluating", "eligible", "queued", "preparing", "applying"} & set(states().values())
        ),
        p,
        60,
    )
    got = states()
    by_title = lambda t: {v for (_, title), v in got.items() if t in title}  # noqa: E731
    assert by_title("Software Engineering") == {"submitted"}
    assert by_title("PhD") == {"rejected"}
    assert by_title("Backend") == {"requires_review"}  # prompt injection in the posting
    sent = portal.submissions
    assert len(sent) == 2 and {x["job"] for x in sent} == {"1"}
    with session_scope() as s:
        apps = list(s.scalars(select(Application).where(Application.submitted_at.is_not(None))))
        assert len(apps) == 2
        for a in apps:
            assert a.confirmation["method"] == "page" and "Thank you for applying" in a.confirmation["text"]
            assert a.documents[0].kind == "resume" and len(a.documents[0].sha256) == 64
            assert all(x["source"] for x in a.answers)
    assert count(SubmitSlot) == 2


@pytest.mark.browser
async def test_emergency_stop_cancels_work_in_progress(portal, ready):
    job_id = add_job(portal.url, "greenhouse")
    p = pool()
    task = asyncio.create_task(p.run())
    while get_job(job_id)[0].status != "applying":
        await asyncio.sleep(0.02)
    with session_scope() as s:
        control.set_state(s, AgentState.STOPPED)
    await asyncio.sleep(2.5)
    assert not [lane for lane, _ in p.running.values() if lane != "misc"]
    assert portal.submissions == [] and get_job(job_id)[0].status == "queued"
    with session_scope() as s:  # resume: the application continues from the start
        control.set_state(s, AgentState.RUNNING)
        s.scalar(select(Job).where(Job.kind == "apply")).run_at = utcnow()
    for _ in range(300):
        if get_job(job_id)[0].status == "submitted":
            break
        await asyncio.sleep(0.1)
    p.shutdown()
    await task
    assert len(portal.submissions) == 1


@pytest.mark.browser
async def test_prepare_then_approve_sends_exactly_what_was_shown(portal, ready):
    set_config(lambda c: (setattr(c, "mode", Mode.PREPARE), setattr(c.submission, "review_generated_text", True)))
    job_id = add_job(portal.url, "ashby")
    await until(lambda: get_job(job_id)[0].status == "requires_review", pool())
    _, app = get_job(job_id)
    item = app.review_items[0]
    assert item["category"] == "generated" and portal.submissions == []
    with session_scope() as s:
        review.answer(
            s,
            s.get_one(Internship, job_id),
            [review.ItemAnswer(question=item["question"], value="I built a lidar pipeline. (edited)")],
        )
    await until(lambda: get_job(job_id)[0].status == "requires_review", pool())
    assert get_job(job_id)[1].review_items[0]["category"] == "approval" and portal.submissions == []
    act(job_id, "approve")
    await until(lambda: get_job(job_id)[0].status == "submitted", pool())
    assert portal.submissions[0]["data"]["why"] == "I built a lidar pipeline. (edited)"
    with session_scope() as s:
        assert s.scalar(
            select(ApprovedAnswer).where(ApprovedAnswer.question.contains("project"))
        ).company_key  # kept for this employer only


@pytest.mark.browser
async def test_cover_letter_approval_does_not_loop(portal, ready):
    letter = ["I study Computer Science at the University of Texas at Austin and I am applying for this internship. " * 2,
              "At UT Robotics Lab I built a Python pipeline that processes lidar logs, cutting analysis time from 40 minutes to 6 minutes. I also wrote C++ unit tests for the motion planner.",
              "ChessCoach is a React and FastAPI web app I created that reviews chess games for 300 monthly users. That project taught me to work across a backend and a frontend.",
              "I would like to work on backend services in Python with the platform team."]  # fmt: skip
    from internagent.pipeline import stages

    async def fake_letter(*_):
        fake_letter.calls += 1
        return "\n\n".join(letter) + f" v{fake_letter.calls}"

    fake_letter.calls = 0
    mp = pytest.MonkeyPatch()
    mp.setattr(stages, "write_cover_letter", fake_letter)
    try:
        set_config(
            lambda c: (
                setattr(c.submission, "cover_letter", "always"),
                setattr(c.submission, "review_generated_text", True),
            )
        )
        job_id = add_job(portal.url, "greenhouse")
        await until(lambda: get_job(job_id)[0].status == "requires_review", pool())
        act(job_id, "approve")
        await until(lambda: get_job(job_id)[0].status == "submitted", pool())
        assert fake_letter.calls == 1 and portal.submissions[0]["data"]["cover_letter"]["pdf"]
    finally:
        mp.undo()


@pytest.mark.browser
async def test_captcha_pauses_and_tells_the_applicant(portal, ready):
    job_id = add_job(portal.url, "greenhouse", mode="captcha")
    await until(lambda: get_job(job_id)[0].status == "requires_review", pool())
    job, app = get_job(job_id)
    assert app.review_items[-1]["category"] == "captcha" and app.submit_started_at is None and portal.submissions == []


@pytest.mark.browser
async def test_unconfirmed_is_resolved_only_by_the_applicant(portal, ready):
    job_id = add_job(portal.url, "generic", mode="silent", company="Medlane")
    import internagent.automation.runner as r

    mp = pytest.MonkeyPatch()
    mp.setattr(r, "CONFIRM_SECONDS", 2)
    try:
        await until(lambda: get_job(job_id)[0].status == "submission_unconfirmed", pool())
    finally:
        mp.undo()
    for action in ("approve", "prepare", "assist", "reject", "reevaluate"):
        with pytest.raises((review.ReviewError, InvalidTransition)):
            act(job_id, action)
    act(job_id, "mark_not_submitted")
    job, app = get_job(job_id)
    assert job.status == "requires_review" and app.submit_started_at is None
    act(job_id, "mark_submitted")
    assert get_job(job_id)[0].status == "submitted"


async def test_ai_outage_waits_without_using_attempts(ready):
    job_id = add_job(MOCK, status="discovered")
    await until(
        lambda: count(Job, Job.kind == "evaluate", Job.state == "queued", Job.error.is_not(None)) == 1,
        pool(ProviderError("connection refused", retryable=True)),
        60,
    )
    assert get_job(job_id)[0].status == "discovered"
    with session_scope() as s:
        job = s.scalar(select(Job).where(Job.kind == "evaluate"))
        assert job.attempts == 0 and job.run_at > utcnow() + timedelta(seconds=60)


async def test_discovery_mode_never_opens_an_application(ready):
    set_config(lambda c: setattr(c, "mode", Mode.DISCOVERY))
    good, waiting = add_job(MOCK, status="discovered"), add_job(MOCK, "lever", status="queued")
    p = pool()
    await until(lambda: get_job(good)[0].status == "eligible" and get_job(waiting)[0].status == "eligible", p)
    assert count(Application) == 0


def test_review_queue_does_not_grow_without_limit(ready):
    set_config(lambda c: setattr(c.submission, "daily_limit", 2))
    for n in range(20):
        add_job(MOCK, company=f"Firm{n} Labs", canonical_key=str(n), status="eligible")
    for _ in range(12):
        tick()
        with session_scope() as s:  # everything prepared lands in review
            for job in s.scalars(select(Internship).where(Internship.status == "queued")):
                s.add(Application(internship_id=job.id, checkpoint={}))
                transition(s, job, Status.REQUIRES_REVIEW)
    assert count(Internship, Internship.status == "requires_review") <= 8


@pytest.mark.parametrize("status", ["requires_review", "eligible"])
async def test_finish_with_me_needs_a_screen(ready, portal, monkeypatch, status):
    """On a server the applicant gets told, and no browser is opened."""
    from internagent.pipeline import stages

    monkeypatch.setattr(stages, "has_display", lambda: False)
    job = add_job(portal.url, status=status)
    await stages.Stages(None, None, None).do_assist(job)
    row, app = get_job(job)
    assert row.status == "requires_review" and "without a screen" in row.status_reason and app is None


@pytest.mark.browser
@pytest.mark.parametrize("ending", ["submitted", "closed"])
async def test_finish_with_me_fills_everything_and_never_submits(portal, ready, monkeypatch, ending):
    """The whole path through the worker. The test plays the applicant; the window is hidden here."""
    from internagent.pipeline import stages

    monkeypatch.setattr(stages, "has_display", lambda: True)
    job_id = add_job(portal.url, status="requires_review", company="Medlane")
    p = pool()
    launch = p.stages.browser

    async def hidden(headless):
        p.window = await launch(True)
        return p.window

    p.stages.browser = hidden
    act(job_id, "assist")

    async def applicant():
        while not (getattr(p, "window", None) and p.window.contexts and p.window.contexts[0].pages):
            await asyncio.sleep(0.1)
        page = p.window.contexts[0].pages[0]
        await page.wait_for_function(
            "document.querySelector('[name=question_6]')?.value"
        )  # the last, conditional field
        await asyncio.sleep(2.5)  # several rounds of the agent watching the page
        assert portal.submissions == []
        first = page.locator("[name=first_name]")
        assert await first.input_value() == "Jordan"
        await first.fill("")
        await asyncio.sleep(2.5)
        assert await first.input_value() == "", "a field the applicant cleared stays cleared"
        if ending == "closed":
            return await page.close()
        await first.fill("Jo")
        await page.locator("button[type=submit], input[type=submit]").first.click()

    person = asyncio.create_task(applicant())
    done = {"submitted": "submitted", "closed": "requires_review"}[ending]
    await until(lambda: person.done() and get_job(job_id)[0].status == done, p, 40)
    await person
    job, app = get_job(job_id)
    if ending == "closed":
        assert app.submit_started_at is None and portal.submissions == []
    else:
        [sub] = portal.submissions
        assert app.submitted_manually and sub["data"]["first_name"] == "Jo" and sub["data"]["last_name"] == "Rivera"


async def test_copies_of_one_role_lead_to_one_submission(portal, ready):
    """The whole agent, allowed to submit on the mock portal, with the same role listed for three cities."""
    cities = ("Austin, TX", "Denver, CO", "Boston, MA")
    ids = [
        add_job(portal.url, status="discovered", company="Medlane", canonical_key=city, locations=[city])
        for city in cities
    ]
    done = lambda: sorted(get_job(i)[0].status for i in ids) == ["rejected", "rejected", "submitted"]  # noqa: E731
    await until(done, pool(), 40)
    assert len(portal.submissions) == 1
