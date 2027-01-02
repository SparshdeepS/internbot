"""Run state, submission guards and crash reconciliation.

Submission protocol
-------------------
1. `authorize_submit` commits `submit_started_at` and a daily slot BEFORE the button is pressed.
2. The button is pressed.
3. The outcome is recorded.

If the process dies between 1 and 3 nobody can know whether the employer received the application, so
recovery marks it "submission unconfirmed" and it is never retried automatically.
"""

from __future__ import annotations

import re
from datetime import datetime, timedelta
from urllib.parse import urlsplit

from sqlalchemy import ColumnElement, delete, func, or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from internagent.automation.runner import Stopped, SubmitBlocked
from internagent.config import AgentState, AppConfig, Mode, load_config, save_config
from internagent.db.models import Application, Internship, Job, Setting, Status, SubmitSlot, utcnow
from internagent.db.session import session_scope
from internagent.events import POSSIBLY_SUBMITTED, record, transition
from internagent.security.urls import is_loopback_host


class Deferred(Exception):
    """Not now: try again at `until`. Does not count as a failed attempt."""

    def __init__(self, reason: str, until: datetime):
        super().__init__(reason)
        self.until = until


def set_state(session: Session, state: AgentState) -> None:
    config = load_config(session)
    if config.agent_state != state:
        config.agent_state = state
        save_config(session, config)
        record(session, "control", f"Agent {state.value}", level="warning" if state == AgentState.STOPPED else "info")


def agent_state() -> AgentState:
    with session_scope() as s:
        return load_config(s).agent_state


def _day(now: datetime) -> str:
    return now.astimezone().strftime("%Y-%m-%d")  # the applicant's local day


def _tomorrow() -> datetime:
    local = utcnow().astimezone()
    return (local + timedelta(days=1)).replace(hour=0, minute=5, second=0, microsecond=0)


def submissions_today(session: Session) -> int:
    return session.scalar(select(func.count()).select_from(SubmitSlot).where(SubmitSlot.day == _day(utcnow()))) or 0


SKIPPED_BY_YOU = "rejected by you"
SAME_ROLE = "same role as another listing"
PLATFORM_NAMES = ("greenhouse", "lever", "ashby", "smartrecruiters", "workday", "generic")
_TAKEN = {
    *POSSIBLY_SUBMITTED,
    Status.ELIGIBLE,
    Status.QUEUED,
    Status.PREPARING,
    Status.APPLYING,
    Status.REQUIRES_REVIEW,
}


def _role(job: Internship) -> set[str]:
    """The title without the place, which some employers append to every copy of a listing."""
    words = job.title_key.split()
    places = set(re.findall(r"[a-z0-9]+", " ".join(job.locations or []).lower()))
    return {w for w in words if w not in places and w != "remote"} or set(words)


def _same_employer(job: Internship) -> ColumnElement[bool]:
    """Job boards write one employer as "Boston Dynamics" and as "bostondynamics"."""
    return func.replace(Internship.company_key, " ", "") == job.company_key.replace(" ", "")


def _other_season(job: Internship, other: Internship) -> bool:
    return bool(job.terms and other.terms and not set(job.terms) & set(other.terms))


_applied = Internship.id.in_(select(Application.internship_id).where(Application.submit_started_at.is_not(None)))


def duplicate_of(session: Session, job: Internship) -> Internship | None:
    """Another listing for the same role that may already have been applied to. The last check before submitting."""
    rows = session.scalars(
        select(Internship)
        .where(
            Internship.id != job.id,
            _same_employer(job),
            or_(Internship.status.in_([*POSSIBLY_SUBMITTED, Status.APPLYING]), _applied),
        )
        .order_by(Internship.id)
    )
    return next((o for o in rows if _role(o) == _role(job) and not _other_season(job, o)), None)


def same_role(session: Session, job: Internship) -> Internship | None:
    """A listing for the same role at the same employer that is already being handled, was applied to, or was skipped.

    Large employers list one role many times, once per city or team. Preparing each copy would mean answering the
    same form again and again.
    """
    role = _role(job)
    if role <= {"intern"}:
        return None  # a bare "Intern" says nothing about the role
    rows = session.scalars(
        select(Internship)
        .where(
            Internship.id != job.id,
            _same_employer(job),
            or_(
                Internship.status.in_(_TAKEN),
                _applied,
                (Internship.status == Status.REJECTED) & (Internship.status_reason == SKIPPED_BY_YOU),
            ),
        )
        .order_by(Internship.id)
    )
    for other in rows:
        if _other_season(job, other):
            continue  # summer and fall are separate internships
        if job.status == Status.QUEUED and other.status in (Status.QUEUED, Status.ELIGIBLE) and other.id > job.id:
            continue  # two copies at the same stage: the first one goes ahead
        if _role(other) == role:
            return other
    return None


def release_copies(session: Session) -> int:
    """Give a skipped copy its chance when the listing it repeated is gone."""
    freed = 0
    for job in session.scalars(
        select(Internship).where(Internship.status == Status.REJECTED, Internship.status_reason.startswith(SAME_ROLE))
    ).all():
        if same_role(session, job) is None:
            for step in (Status.EVALUATING, Status.DISCOVERED):
                transition(session, job, step, "the other listing is gone")
            session.flush()
            freed += 1
    return freed


def judge_again(session: Session) -> int:
    """After the applicant changed what they want, every listing without an application is judged afresh."""
    result = session.execute(
        update(Internship)
        .where(
            Internship.status.in_([Status.REJECTED, Status.REQUIRES_REVIEW, Status.ELIGIBLE]),
            Internship.status_reason != SKIPPED_BY_YOU,
            Internship.id.not_in(select(Application.internship_id)),
        )
        .values(
            status=Status.DISCOVERED,
            status_reason="what you want has changed",
            status_changed_at=utcnow(),
            score=None,
            evaluation=None,
        )
        .execution_options(synchronize_session="fetch")
    )
    return result.rowcount  # type: ignore[attr-defined, no-any-return]


def check_quota(session: Session) -> None:
    """Raise Deferred when the daily limit or the minimum gap between submissions is not satisfied."""
    limits = load_config(session).submission
    if submissions_today(session) >= limits.daily_limit:
        raise Deferred(f"the daily limit of {limits.daily_limit} is reached", _tomorrow())
    last = session.scalar(select(func.max(Application.submit_started_at)))
    if last and (wait := last + timedelta(seconds=limits.min_seconds_between)) > utcnow():
        raise Deferred("waiting between submissions", wait)


def _serialize(session: Session) -> None:
    """Hold one database-wide lock until commit, so the checks below and the marker are a single step.

    Writing first matters: a read followed by a write can see two different states on SQLite, which once let
    three parallel submissions through a limit of two.
    """
    locked = session.execute(update(Setting).where(Setting.key == "submit_lock").values(value=utcnow().isoformat()))
    if locked.rowcount == 0:  # type: ignore[attr-defined]
        session.add(Setting(key="submit_lock", value=""))
        session.flush()


def may_submit(url: str, config: AppConfig) -> bool:
    """Whether the agent itself may press submit on this site. Mock portals are always allowed."""
    return is_loopback_host(urlsplit(url).hostname or "") or config.submission.auto_submit


def set_automation(session: Session, *, fill: bool, submit: bool) -> None:
    """The two switches in the top bar. Submitting includes filling in."""
    config = load_config(session)
    was = (config.mode, config.submission.auto_submit)
    config.submission.auto_submit = submit
    config.mode = Mode.AUTONOMOUS if submit else Mode.PREPARE if fill else Mode.DISCOVERY
    if submit and not any(p.submit == "auto" for p in config.platforms.values()):
        # Every site starts at "ask me first", which would leave the switch without effect. Single sites can be
        # set back in Settings, and that choice is kept from then on.
        for name in PLATFORM_NAMES:
            policy = config.platform(name)
            config.platforms[name] = policy.model_copy(update={"submit": "auto"})
    save_config(session, config)
    if was != (config.mode, submit):
        what = "on: applications are sent without asking" if submit else "off: you press submit"
        record(session, "control", f"Automatic submitting is {what}", level="warning" if submit else "info")


def authorize_submit(application_id: int, url: str, *, assisted: bool = False) -> None:
    """The only place that permits pressing submit. Commits the write-ahead marker.

    `assisted` means a person presses the button in a visible window. The real-submission switch limits the agent,
    not the applicant, so it does not apply there.
    """
    try:
        with session_scope() as s:
            _serialize(s)
            config = load_config(s)
            app = s.get_one(Application, application_id)
            job = app.internship
            if config.agent_state == AgentState.STOPPED:
                raise Stopped
            if not assisted and not may_submit(url, config):
                raise SubmitBlocked(
                    "automatic submitting is switched off; use “Finish it with me” and press submit yourself"
                )
            if app.submit_started_at is not None:
                raise SubmitBlocked("a submission was already started for this internship")
            if job.status != Status.APPLYING:
                raise SubmitBlocked(f"the internship is {job.status}, not applying")
            if other := duplicate_of(s, job):
                raise SubmitBlocked(f"you may already have applied to this role (internship {other.id})")
            if not assisted:
                if config.agent_state != AgentState.RUNNING:
                    raise Stopped
                check_quota(s)
                day = _day(utcnow())
                taken = set(s.scalars(select(SubmitSlot.slot).where(SubmitSlot.day == day)))
                free = next(n for n in range(1, len(taken) + 2) if n not in taken)
                s.add(SubmitSlot(day=day, slot=free, application_id=app.id))
            app.submit_started_at = utcnow()
    except IntegrityError as exc:  # another worker took the same slot at the same moment
        raise Deferred("another submission started at the same time", utcnow() + timedelta(seconds=30)) from exc


def clear_submit_marker(application_id: int) -> None:
    """Only for cases where it is certain that nothing was sent."""
    with session_scope() as s:
        s.get_one(Application, application_id).submit_started_at = None
        s.execute(delete(SubmitSlot).where(SubmitSlot.application_id == application_id))


def settle_interrupted(session: Session, job: Internship, why: str, *, assisted: bool = False) -> None:
    """Move an internship whose work was cut off to the safe next state."""
    if job.status == Status.EVALUATING:
        transition(session, job, Status.DISCOVERED, why)
    elif job.status in (Status.PREPARING, Status.APPLYING):
        app = job.application
        if app and app.submit_started_at and not app.submitted_at:
            if job.status == Status.PREPARING:  # cannot normally happen; go through the legal path
                transition(session, job, Status.APPLYING)
            transition(
                session, job, Status.SUBMISSION_UNCONFIRMED, f"{why} after submit was pressed; check before retrying"
            )
        else:
            transition(session, job, Status.REQUIRES_REVIEW if assisted else Status.QUEUED, why)


def reconcile() -> int:
    """Repair internships left mid-flight by a crash. Skips those a live worker still holds."""
    fixed = 0
    with session_scope() as s:
        held = {j.payload.get("internship_id") for j in s.scalars(select(Job).where(Job.state == "running"))}
        for job in s.scalars(
            select(Internship).where(Internship.status.in_([Status.EVALUATING, Status.PREPARING, Status.APPLYING]))
        ):
            if job.id not in held:
                settle_interrupted(s, job, "interrupted")
                fixed += 1
    return fixed
