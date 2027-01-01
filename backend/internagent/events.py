"""Activity log and the internship status state machine."""

from __future__ import annotations

import logging
from typing import Any

from sqlalchemy.orm import Session

from internagent.db.models import Event, Internship, Status, utcnow
from internagent.security.redact import redact, redact_text

log = logging.getLogger("internagent")
S = Status

_POST_SUBMIT = {S.INTERVIEW, S.ASSESSMENT, S.OFFER, S.EMPLOYER_REJECTED, S.CLOSED}
TRANSITIONS: dict[Status, set[Status]] = {
    S.DISCOVERED: {S.EVALUATING, S.REJECTED, S.CLOSED},
    S.EVALUATING: {S.DISCOVERED, S.ELIGIBLE, S.REQUIRES_REVIEW, S.REJECTED, S.CLOSED},
    S.ELIGIBLE: {S.EVALUATING, S.QUEUED, S.REQUIRES_REVIEW, S.REJECTED, S.SUBMITTED, S.CLOSED},
    S.QUEUED: {S.ELIGIBLE, S.EVALUATING, S.PREPARING, S.REQUIRES_REVIEW, S.REJECTED, S.CLOSED},
    S.PREPARING: {S.QUEUED, S.APPLYING, S.REQUIRES_REVIEW, S.FAILED, S.CLOSED},
    S.APPLYING: {S.QUEUED, S.SUBMITTED, S.SUBMISSION_UNCONFIRMED, S.REQUIRES_REVIEW, S.FAILED, S.CLOSED},
    S.REQUIRES_REVIEW: {S.EVALUATING, S.ELIGIBLE, S.QUEUED, S.REJECTED, S.SUBMITTED, S.CLOSED},
    S.SUBMISSION_UNCONFIRMED: {S.SUBMITTED, S.REQUIRES_REVIEW} | _POST_SUBMIT,
    S.FAILED: {S.QUEUED, S.REQUIRES_REVIEW, S.REJECTED, S.SUBMITTED, S.CLOSED},
    S.REJECTED: {S.EVALUATING, S.ELIGIBLE, S.CLOSED},
    S.SUBMITTED: _POST_SUBMIT,
    S.ASSESSMENT: _POST_SUBMIT,
    S.INTERVIEW: _POST_SUBMIT,
    S.OFFER: _POST_SUBMIT,
    S.EMPLOYER_REJECTED: _POST_SUBMIT,
    S.CLOSED: {S.DISCOVERED},
}
# Once here, nothing may ever submit for this internship again without the applicant saying so.
POSSIBLY_SUBMITTED = {S.SUBMITTED, S.SUBMISSION_UNCONFIRMED, S.INTERVIEW, S.ASSESSMENT, S.OFFER, S.EMPLOYER_REJECTED}


class InvalidTransition(RuntimeError):
    pass


def record(
    session: Session,
    kind: str,
    message: str,
    *,
    level: str = "info",
    internship_id: int | None = None,
    data: dict[str, Any] | None = None,
    screenshot_id: int | None = None,
) -> Event:
    event = Event(
        kind=kind,
        message=redact_text(message),
        level=level,
        internship_id=internship_id,
        data=redact(data) if data else None,
        screenshot_id=screenshot_id,
    )
    session.add(event)
    log.log(logging.getLevelNamesMapping()[level.upper()], message, extra={"data": {"kind": kind, **(data or {})}})
    return event


def transition(session: Session, item: Internship, new: Status, reason: str = "") -> None:
    old = Status(item.status)
    if old == new:
        item.status_reason = reason or item.status_reason
        return
    if new not in TRANSITIONS[old]:
        raise InvalidTransition(f"{old} -> {new} is not allowed (internship {item.id})")
    item.status = new
    item.status_changed_at = utcnow()
    item.status_reason = redact_text(reason)
    if new == S.ELIGIBLE:
        item.ever_eligible = True
    level = "warning" if new in (S.FAILED, S.SUBMISSION_UNCONFIRMED) else "info"
    record(
        session,
        "status",
        f"{item.company}: {item.title} is now {new.replace('_', ' ')}" + (f" ({reason})" if reason else ""),
        level=level,
        internship_id=item.id,
        data={"from": old.value, "to": new.value},
    )
