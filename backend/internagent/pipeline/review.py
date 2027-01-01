"""What the applicant can do with an internship: answer, approve, reject, correct, retry."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from internagent.answers.resolver import save_approved
from internagent.db.models import Application, Internship, Status, utcnow
from internagent.events import POSSIBLY_SUBMITTED, record, transition
from internagent.pipeline.control import SKIPPED_BY_YOU
from internagent.pipeline.queue import enqueue


class ReviewError(ValueError):
    pass


class ItemAnswer(BaseModel):
    question: str = Field(min_length=1)
    value: Any
    scope: Literal["always", "company"] = "company"


def _application(s: Session, job: Internship) -> Application:
    if job.application:
        return job.application
    app = Application(internship_id=job.id, checkpoint={})
    s.add(app)
    s.flush()
    s.refresh(job)
    return app


def _requeue(s: Session, job: Internship) -> None:
    transition(s, job, Status.QUEUED, "released by you")
    enqueue(
        s,
        "apply",
        {"internship_id": job.id, "requested": True},
        key=f"work:{job.id}",
        priority=1,
        max_attempts=3,
        expedite=True,
    )


def answer(s: Session, job: Internship, answers: list[ItemAnswer]) -> None:
    """Store answers for reuse, then continue the application."""
    if job.status != Status.REQUIRES_REVIEW or not job.application:
        raise ReviewError("this application is not waiting for answers")
    items = {i["question"]: i for i in job.application.review_items or [] if i["question"]}
    for a in answers:
        item = items.get(a.question)
        if item is None:
            raise ReviewError(f"unknown question: {a.question[:80]}")
        if item["options"]:
            bad = [v for v in (a.value if isinstance(a.value, list) else [a.value]) if v not in item["options"]]
            if bad:
                raise ReviewError(f"'{bad[0]}' is not one of the options")
        if item["reason"] == "check the generated cover letter":
            save_approved(s, "cover letter for this role " + job.title, a.value, job.company, company_only=True)
        else:
            save_approved(s, a.question, a.value, job.company, company_only=a.scope == "company")
    missing = [q for q, i in items.items() if i["required"] and q not in {a.question for a in answers}]
    if missing:
        raise ReviewError(f"still unanswered: {missing[0][:80]}")
    _requeue(s, job)


def approve(s: Session, job: Internship) -> None:
    """Submit this one application, whatever the operating mode. Freezes the answers that were shown."""
    if job.status not in (Status.REQUIRES_REVIEW, Status.ELIGIBLE, Status.FAILED):
        raise ReviewError(f"cannot approve while {job.status.replace('_', ' ')}")
    app = _application(s, job)
    if app.submit_started_at:
        raise ReviewError("a submission was already started; confirm its outcome first")
    for a in app.answers or []:
        if a["source"] not in ("ai", "ai_fallback"):
            continue
        if a["detail"] == "cover letter":
            if a.get("text"):
                save_approved(s, "cover letter for this role " + job.title, a["text"], job.company, company_only=True)
        elif a["value"] is not None:
            save_approved(s, a["question"], a["value"], job.company, company_only=True)
    app.user_approved = True
    _requeue(s, job)


def act(s: Session, job: Internship, action: str) -> None:
    status = Status(job.status)
    app = job.application
    if action == "approve":
        approve(s, job)
    elif action == "reject":
        if status in POSSIBLY_SUBMITTED:
            raise ReviewError("this was already submitted")
        transition(s, job, Status.REJECTED, SKIPPED_BY_YOU)
    elif action == "prepare":  # override a rejection or a low score
        if status == Status.REJECTED:
            transition(s, job, Status.ELIGIBLE, "overruled by you")
        _requeue(s, job)
    elif action == "reevaluate":
        if status in POSSIBLY_SUBMITTED or status in (Status.PREPARING, Status.APPLYING):
            raise ReviewError("too late to evaluate this again")
        for step in (Status.EVALUATING, Status.DISCOVERED):
            transition(s, job, step, "evaluating again")
        enqueue(
            s, "evaluate", {"internship_id": job.id}, key=f"work:{job.id}", priority=1, max_attempts=4, expedite=True
        )
    elif action == "assist":
        if status not in (Status.REQUIRES_REVIEW, Status.ELIGIBLE, Status.FAILED):
            raise ReviewError("this cannot be opened for manual submission now")
        if app and app.submit_started_at:
            raise ReviewError("a submission was already started; confirm its outcome first")
        enqueue(s, "assist", {"internship_id": job.id}, key=f"work:{job.id}", priority=1, max_attempts=1, expedite=True)
    elif action == "mark_submitted":
        if status in POSSIBLY_SUBMITTED - {Status.SUBMISSION_UNCONFIRMED}:
            raise ReviewError("already recorded as submitted")
        row = _application(s, job)
        row.submit_started_at = row.submit_started_at or utcnow()
        row.submitted_at, row.submitted_manually = utcnow(), True
        row.confirmation = (row.confirmation or {}) | {"method": "stated by applicant"}
        transition(s, job, Status.SUBMITTED, "confirmed by you")
    elif action == "mark_not_submitted":
        if status != Status.SUBMISSION_UNCONFIRMED or not app:
            raise ReviewError("only an unconfirmed submission can be reset")
        s.flush()
        app.submit_started_at, app.user_approved = None, False
        transition(s, job, Status.REQUIRES_REVIEW, "you confirmed it was not received")
        record(s, "application", "Submission marker cleared by you", internship_id=job.id, level="warning")
    elif action in (Status.INTERVIEW, Status.ASSESSMENT, Status.OFFER, Status.EMPLOYER_REJECTED, Status.CLOSED):
        transition(s, job, Status(action), "set by you")
    else:
        raise ReviewError(f"unknown action {action}")
