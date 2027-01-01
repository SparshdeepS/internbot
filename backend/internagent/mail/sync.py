"""Applies recognised emails to application statuses."""

from __future__ import annotations

from datetime import timedelta

import httpx
from sqlalchemy import select

from internagent.db.models import Internship, MailMessage, Status
from internagent.db.session import session_scope
from internagent.events import POSSIBLY_SUBMITTED, TRANSITIONS, record, transition
from internagent.mail.classify import NEXT_STATUS, Mail, classify_mail, match_application
from internagent.mail.oauth import fetch_recent

# An older email must not undo later progress.
_RANK = {
    Status.SUBMISSION_UNCONFIRMED: 0,
    Status.SUBMITTED: 1,
    Status.ASSESSMENT: 2,
    Status.INTERVIEW: 3,
    Status.OFFER: 4,
    Status.EMPLOYER_REJECTED: 5,
}


def apply_mail(provider: str, messages: list[Mail]) -> int:
    changed = 0
    with session_scope() as s:
        seen = set(s.scalars(select(MailMessage.message_id).where(MailMessage.provider == provider)))
        applied = list(s.scalars(select(Internship).where(Internship.status.in_(POSSIBLY_SUBMITTED))))
        for mail in sorted(
            (m for m in messages if m.id not in seen), key=lambda m: (m.received_at is None, m.received_at)
        ):
            category = classify_mail(mail)
            if category is None:
                continue
            job = match_application(mail, applied)
            app = job.application if job else None
            if (
                app
                and app.submit_started_at
                and mail.received_at
                and mail.received_at < app.submit_started_at - timedelta(minutes=5)
            ):
                job = None  # predates this application
            s.add(
                MailMessage(
                    provider=provider,
                    message_id=mail.id,
                    received_at=mail.received_at,
                    sender=mail.sender[:300],
                    subject=mail.subject[:500],
                    category=category,
                    internship_id=job.id if job else None,
                )
            )
            if job is None:
                continue
            new = NEXT_STATUS[category]
            old = Status(job.status)
            if new in TRANSITIONS[old] and _RANK[new] > _RANK[old]:
                if category == "confirmation" and job.application:
                    job.application.submitted_at = mail.received_at
                    job.application.confirmation = (job.application.confirmation or {}) | {"method": "email"}
                transition(s, job, new, f"{category} email received")
                changed += 1
        if changed:
            record(s, "mail", f"Updated {changed} application{'s' if changed != 1 else ''} from email")
    return changed


async def sync_mail(transport: httpx.AsyncBaseTransport | None = None) -> int:
    provider, messages = await fetch_recent(transport=transport)
    return apply_mail(provider, messages) if messages else 0
