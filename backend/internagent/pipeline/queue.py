"""Persistent job queue with leases. Works on SQLite and PostgreSQL without extra services."""

from __future__ import annotations

import random
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from internagent.db.models import Job, utcnow
from internagent.db.session import session_scope

LEASE = timedelta(seconds=60)


def enqueue(
    session: Session,
    kind: str,
    payload: dict[str, Any] | None = None,
    *,
    key: str | None = None,
    priority: int = 100,
    run_at: datetime | None = None,
    max_attempts: int = 5,
    expedite: bool = False,
) -> Job | None:
    """Add a job. Returns None when one with the same key is already waiting or running.

    `expedite` ends a backoff early. Only for requests by the applicant: the scheduler calls this every few seconds.
    """
    key = key or f"{kind}:{sorted((payload or {}).items())}"
    existing = session.scalar(select(Job).where(Job.dedupe_key == key))
    if existing:
        if existing.state == "queued" and expedite:
            existing.run_at = min(existing.run_at, utcnow())
            existing.kind, existing.payload, existing.priority = kind, payload or {}, priority
        return None
    job = Job(
        kind=kind,
        payload=payload or {},
        dedupe_key=key,
        priority=priority,
        run_at=run_at or utcnow(),
        max_attempts=max_attempts,
    )
    session.add(job)
    session.flush()
    return job


def claim(worker_id: str, kinds: list[str]) -> Job | None:
    """Take the next ready job. The conditional UPDATE makes this safe with several workers."""
    if not kinds:
        return None
    with session_scope() as s:
        for _ in range(5):
            now = utcnow()
            job_id = s.scalar(
                select(Job.id)
                .where(Job.state == "queued", Job.run_at <= now, Job.kind.in_(kinds))
                .order_by(Job.priority, Job.run_at, Job.id)
                .limit(1)
            )
            if job_id is None:
                return None
            won = s.execute(
                update(Job)
                .where(Job.id == job_id, Job.state == "queued")
                .values(state="running", worker_id=worker_id, lease_until=now + LEASE, attempts=Job.attempts + 1)
            )
            if won.rowcount == 1:  # type: ignore[attr-defined]
                s.flush()
                return s.get(Job, job_id, populate_existing=True)
    return None


def heartbeat(worker_id: str) -> None:
    with session_scope() as s:
        s.execute(
            update(Job).where(Job.worker_id == worker_id, Job.state == "running").values(lease_until=utcnow() + LEASE)
        )


def finish(job_id: int) -> None:
    with session_scope() as s:
        if job := s.get(Job, job_id):
            job.state, job.dedupe_key, job.finished_at, job.lease_until, job.error = "done", None, utcnow(), None, None


def retry_later(job_id: int, error: str, *, delay: timedelta | None = None, count_attempt: bool = True) -> bool:
    """Reschedule with exponential backoff. Returns False when attempts are used up and the job is dead."""
    with session_scope() as s:
        job = s.get(Job, job_id)
        if job is None:
            return False
        if not count_attempt:
            job.attempts = max(0, job.attempts - 1)
        job.error, job.lease_until, job.worker_id = error[:1000], None, None
        if count_attempt and job.attempts >= job.max_attempts:
            job.state, job.dedupe_key, job.finished_at = "dead", None, utcnow()
            return False
        seconds = min(30 * 2 ** (max(job.attempts, 1) - 1), 3600) * random.uniform(0.8, 1.2)
        job.state, job.run_at = "queued", utcnow() + (delay or timedelta(seconds=seconds))
        return True


def kill(job_id: int, error: str) -> None:
    with session_scope() as s:
        if job := s.get(Job, job_id):
            job.state, job.dedupe_key, job.error, job.finished_at = "dead", None, error[:1000], utcnow()


def recover_expired(own_id: str = "") -> list[Job]:
    """Put jobs whose worker vanished back in the queue.

    A worker skips its own jobs: after the computer sleeps its leases look expired although it still runs them.
    """
    with session_scope() as s:
        jobs = list(
            s.scalars(select(Job).where(Job.state == "running", Job.lease_until < utcnow(), Job.worker_id != own_id))
        )
        for job in jobs:
            job.state, job.worker_id, job.lease_until, job.run_at = "queued", None, None, utcnow()
        return jobs
