"""Turns time and state into jobs. Every enqueue is keyed, so ticking twice is harmless."""

from __future__ import annotations

import re
from datetime import timedelta

from sqlalchemy import func, or_, select, true
from sqlalchemy.orm import Session

from internagent.config import AgentState, AppConfig, Mode, get_setting, load_config, put_setting
from internagent.db.models import Application, Internship, Job, Sighting, Source, Status, utcnow
from internagent.db.session import session_scope
from internagent.events import transition
from internagent.pipeline import control
from internagent.pipeline.queue import enqueue
from internagent.profile.service import load_profile

FOUND_BATCH = 30


def _due(session: Session, name: str, every: timedelta) -> bool:
    last = get_setting(session, f"last_{name}")
    now = utcnow()
    if last and now.timestamp() - last < every.total_seconds():
        return False
    put_setting(session, f"last_{name}", now.timestamp())
    return True


def tick() -> None:
    with session_scope() as s:
        config = load_config(s)
        if _due(s, "maintenance", timedelta(hours=config.retention.backup_hours)):
            enqueue(s, "maintenance", key="maintenance", priority=500)
        if config.agent_state != AgentState.RUNNING:
            return
        now = utcnow()
        finding = config.discovery.find_employers
        mine = or_(~Source.found, Source.watchlisted)
        for src in s.scalars(
            select(Source).where(Source.enabled, or_(mine, Source.platform == "github") if finding else mine)
        ):
            every = timedelta(minutes=src.interval_minutes or config.discovery.interval_minutes)
            every *= min(2**src.failures, 24) if src.failures else 1
            if src.last_run_at is None or src.last_run_at + every <= now:
                enqueue(
                    s,
                    "discover",
                    {"source_id": src.id},
                    key=f"discover:{src.id}",
                    priority=10 if src.watchlisted else 50,
                    max_attempts=3,
                )
        if finding:
            _find(s, config)
        if config.mail.provider != "none" and _due(s, "mail", timedelta(minutes=config.mail.sync_minutes)):
            enqueue(s, "mail", key="mail", priority=60, max_attempts=3)
        profile = load_profile(s)
        if profile.missing_essentials():
            return  # nothing can be judged without a profile

        watched = select(Sighting.internship_id).join(Source).where(Source.watchlisted)
        waiting = select(func.count()).select_from(Job).where(Job.kind == "evaluate", Job.state == "queued")
        if (s.scalar(waiting) or 0) < 50:
            # A local model needs seconds per posting, so titles that name a wanted role go first.
            words = [
                re.sub(r"(?<=engineer)ing$|(?<=\w{3})s$", "", w.strip().lower())
                for w in profile.preferences.role_keywords
                if w.strip()
            ]
            wanted = (
                or_(*(func.lower(Internship.title).contains(w, autoescape=True) for w in words)) if words else true()
            )
            rows = s.execute(
                select(Internship.id, Internship.posted_at, Internship.id.in_(watched), wanted)
                .where(Internship.status == Status.DISCOVERED)
                .order_by(Internship.id.in_(watched).desc(), wanted.desc(), Internship.posted_at.desc().nulls_last())
                .limit(100)
            ).all()
            for id_, posted, watch, hit in rows:
                age = min((now - posted).days, 60) if posted else 30
                enqueue(
                    s,
                    "evaluate",
                    {"internship_id": id_},
                    key=f"work:{id_}",
                    priority=100 + age - 50 * bool(watch) + 200 * (not hit),
                    max_attempts=4,
                )

        for job in s.scalars(select(Internship).where(Internship.status == Status.QUEUED)):
            _enqueue_apply(s, job)
        if config.mode == Mode.DISCOVERY:
            return
        # Do not prepare more than the applicant could send in a day; the rest stays eligible.
        pipeline = (
            s.scalar(
                select(func.count())
                .select_from(Internship)
                .join(Application)
                .where(
                    Internship.status.in_([Status.REQUIRES_REVIEW, Status.QUEUED, Status.PREPARING, Status.APPLYING])
                )
            )
            or 0
        )
        queued_new = (
            s.scalar(
                select(func.count())
                .select_from(Internship)
                .outerjoin(Application)
                .where(Internship.status == Status.QUEUED, Application.id.is_(None))
            )
            or 0
        )
        room = config.submission.daily_limit - pipeline - queued_new
        if config.mode == Mode.AUTONOMOUS:
            # Items waiting for a person must not stall the rest.
            room = config.submission.daily_limit - control.submissions_today(s) - queued_new
            room = min(room, 3 * config.submission.daily_limit - pipeline)
        if room > 0:
            for job in s.scalars(
                select(Internship)
                .where(Internship.status == Status.ELIGIBLE)
                .order_by(
                    Internship.id.in_(watched).desc(),
                    Internship.score.desc().nulls_last(),
                    Internship.posted_at.desc().nulls_last(),
                )
                .limit(room)
            ):
                transition(s, job, Status.QUEUED)
                _enqueue_apply(s, job)


def _find(s: Session, config: AppConfig) -> None:
    """Work through the employers the agent found, a few at a time, behind the applicant's own sources."""
    if _due(s, "find", timedelta(hours=24)):
        enqueue(s, "find", key="find", priority=20, max_attempts=3)
    waiting = select(func.count()).select_from(Job).where(Job.kind == "discover", Job.state == "queued")
    if (s.scalar(waiting) or 0) >= FOUND_BATCH:
        return
    before = utcnow() - timedelta(hours=config.discovery.employer_interval_hours)
    due = (
        select(Source.id)
        .where(Source.enabled, Source.found, ~Source.watchlisted, Source.platform != "github")
        .where(or_(Source.last_run_at.is_(None), Source.last_run_at <= before))
        .order_by(Source.last_run_at.asc().nulls_first(), Source.id)
        .limit(FOUND_BATCH)
    )
    for id_ in s.scalars(due).all():
        enqueue(s, "discover", {"source_id": id_}, key=f"discover:{id_}", priority=80, max_attempts=3)


def _enqueue_apply(s: Session, job: Internship) -> None:
    enqueue(
        s,
        "apply",
        {"internship_id": job.id},
        key=f"work:{job.id}",
        priority=int(100 - (job.score or 0)),
        max_attempts=3,
    )
