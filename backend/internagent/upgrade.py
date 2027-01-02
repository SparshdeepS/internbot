"""One-time repairs of data written by earlier versions. Each runs once per installation."""

from __future__ import annotations

from sqlalchemy import select, update

from internagent.config import get_setting, load_config, put_setting, save_config
from internagent.db.models import Internship, Source, Status
from internagent.db.session import session_scope
from internagent.events import record, transition

# Endings that earlier versions reported because they could not see the Apply, Next or Submit button,
# or because the browser had closed.
_WRONG = ("no application form was found", "could not find the submit button", "Page.", "Locator.", "browser problem")


def upgrade() -> None:
    with session_scope() as s:
        if get_setting(s, "upgrade_forms"):
            return
        put_setting(s, "upgrade_forms", True)
        config = load_config(s)
        if config.ai.primary.kind == "ollama" and config.ai.primary.timeout_seconds == 180:  # the former default
            config.ai.primary.timeout_seconds = 600
            save_config(s, config)
        s.execute(
            update(Source)
            .where(Source.found, ~Source.enabled, Source.last_error.startswith("JSONDecodeError"))
            .values(enabled=True, failures=0, last_error=None)
        )
        again = 0
        rows = select(Internship).where(Internship.status.in_([Status.FAILED, Status.REQUIRES_REVIEW]))
        for job in s.scalars(rows).all():
            app = job.application
            if app and not app.submit_started_at and job.status_reason.startswith(_WRONG):
                transition(s, job, Status.QUEUED, "trying again after an update")
                again += 1
        if again:
            record(s, "control", f"Updated: {again} applications that could not be filled in are tried again")
