"""What each job kind does. Stages own all database state; the runner only drives the browser."""

from __future__ import annotations

import asyncio
import hashlib
import os
import re
import sys
from collections.abc import Awaitable, Callable
from datetime import timedelta
from typing import Any

from playwright.async_api import Browser
from playwright.async_api import Error as PlaywrightError
from sqlalchemy import delete, select, update
from sqlalchemy.orm import Session

from internagent.ai.service import AIInvalid, AIService, AIUnavailable
from internagent.answers.resolver import Context, Resolver, load_approved, question_key
from internagent.automation.forms import Upload
from internagent.automation.platforms import SiteDown
from internagent.automation.runner import Mode as RunMode
from internagent.automation.runner import Outcome, Plan, Runner, Stopped, review_item
from internagent.blobs import get_blob, put_blob
from internagent.config import AgentState, AppConfig, Mode, load_config
from internagent.db.models import (
    AICache,
    Application,
    ApprovedAnswer,
    Blob,
    Document,
    Event,
    Internship,
    Job,
    PortalAccount,
    Resume,
    Status,
    utcnow,
)
from internagent.db.session import backup, session_scope
from internagent.discovery.employers import find_employers
from internagent.discovery.engine import enrich, run_source
from internagent.discovery.http import FetchError, PoliteClient
from internagent.documents.cover_letter import letter_pdf, write_cover_letter
from internagent.documents.resumes import safe_filename, select_resume, tailor_resume
from internagent.events import record, transition
from internagent.matching.evaluator import decide, evaluate
from internagent.matching.rules import apply_rules, title_matches
from internagent.pipeline import control
from internagent.profile.schema import ProfileData
from internagent.profile.service import load_profile

_GONE = re.compile(r"has been closed|crashed|connection closed", re.I)
BrowserFactory = Callable[[bool], Awaitable[Browser]]


def has_display() -> bool:
    return not sys.platform.startswith("linux") or bool(os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"))


class BrowserMissing(RuntimeError):
    """Trying again will not help until the applicant installs a browser."""


class Retry(Exception):
    """Temporary problem. `counts` is False when waiting is not the job's fault (model offline)."""

    def __init__(self, reason: str, *, delay: timedelta | None = None, counts: bool = True):
        super().__init__(reason)
        self.delay, self.counts = delay, counts


class Stages:
    def __init__(self, ai: AIService, client: PoliteClient, browser: BrowserFactory):
        self.ai, self.client, self.browser = ai, client, browser

    async def run(self, job: Job) -> None:
        await getattr(self, f"do_{job.kind}")(**job.payload)

    # -- discovery ---------------------------------------------------------------------------------

    async def do_discover(self, source_id: int) -> None:
        try:
            await run_source(source_id, self.client)
        except FetchError as exc:
            if exc.retryable:
                raise Retry(str(exc)) from exc
            # Permanent problem: shown on the source; the scheduler tries again at the next interval.

    async def do_find(self) -> None:
        try:
            await find_employers(self.client)
        except FetchError as exc:
            if exc.retryable:
                raise Retry(str(exc)) from exc

    # -- evaluation --------------------------------------------------------------------------------

    def _rules(self, s: Session, job: Internship) -> tuple[AppConfig, ProfileData, Any]:
        config, profile = load_config(s), load_profile(s)
        return config, profile, apply_rules(job, profile, config)

    async def do_evaluate(self, internship_id: int) -> None:
        with session_scope() as s:
            job = s.get(Internship, internship_id)
            if job is None or job.status not in (Status.DISCOVERED, Status.EVALUATING):
                return
            transition(s, job, Status.EVALUATING)
            config, profile, rules = self._rules(s, job)
            if rules.rejections:
                return self._reject(s, job, rules)
            if other := control.same_role(s, job):
                return self._skip_copy(s, job, other)
            thin = len(job.description) < 200
        if thin:
            try:
                if not await enrich(internship_id, self.client):
                    return
            except FetchError as exc:
                if exc.retryable:
                    with session_scope() as s:
                        control.settle_interrupted(
                            s, s.get_one(Internship, internship_id), "the posting could not be fetched yet"
                        )
                    raise Retry(str(exc)) from exc
            with session_scope() as s:
                job = s.get_one(Internship, internship_id)
                config, profile, rules = self._rules(s, job)
                if rules.rejections:
                    return self._reject(s, job, rules)
                if len(job.description) < 200:
                    if not title_matches(job.title, profile):
                        rules.rejections.append("the posting could not be read, and its title matches no role you want")
                        return self._reject(s, job, rules)
                    job.evaluation = {"rules": rules.checks}
                    return transition(s, job, Status.REQUIRES_REVIEW, "the posting could not be read automatically")
        try:
            result = await evaluate(self.ai, job, profile, rules, config)
        except AIUnavailable as exc:
            with session_scope() as s:
                transition(s, s.get_one(Internship, internship_id), Status.DISCOVERED, "waiting for the AI model")
            raise Retry(str(exc), delay=timedelta(minutes=2), counts=False) from exc
        except AIInvalid as exc:
            with session_scope() as s:
                job = s.get_one(Internship, internship_id)
                job.evaluation = {"rules": rules.checks}
                transition(s, job, Status.REQUIRES_REVIEW, "the model could not evaluate this posting")
                record(s, "ai", str(exc), level="warning", internship_id=job.id)
            return
        with session_scope() as s:
            job = s.get_one(Internship, internship_id)
            job.evaluation, job.score = result, result["score"]
            if other := control.same_role(s, job):  # a copy may have been judged in the meantime
                return self._skip_copy(s, job, other)
            status, why = decide(result, job, config)
            transition(s, job, status, why)

    @staticmethod
    def _skip_copy(s: Session, job: Internship, other: Internship) -> None:
        job.evaluation = (job.evaluation or {}) | {"same_as": other.id}
        where = "that you skipped" if other.status == Status.REJECTED else f"(#{other.id})"
        transition(s, job, Status.REJECTED, f"{control.SAME_ROLE} {where}")

    @staticmethod
    def _reject(s: Session, job: Internship, rules: Any) -> None:
        job.evaluation = {"rules": rules.checks, "rejections": rules.rejections}
        job.score = None
        transition(s, job, Status.REJECTED, rules.rejections[0])

    # -- applying ----------------------------------------------------------------------------------

    def _run_mode(self, config: AppConfig, job: Internship, app: Application) -> RunMode:
        allowed = config.mode == Mode.AUTONOMOUS and config.platform(job.platform).submit == "auto"
        if (app.user_approved or allowed) and control.may_submit(job.apply_url, config):
            return "submit"
        return "prepare"

    async def do_apply(self, internship_id: int, requested: bool = False) -> None:
        """`requested` means the applicant asked for this one, so discovery-only mode does not apply."""
        with session_scope() as s:
            job = s.get(Internship, internship_id)
            if job is None or job.status != Status.QUEUED:
                return
            config = load_config(s)
            app = job.application or Application(internship_id=job.id, checkpoint={})
            if config.mode == Mode.DISCOVERY and not (requested or app.user_approved):
                return transition(s, job, Status.ELIGIBLE, "application preparation is off")
            if app.submit_started_at:
                transition(s, job, Status.REQUIRES_REVIEW, "a submission was already started")
                return
            if not requested and not job.application and (copy := control.same_role(s, job)):
                return self._skip_copy(s, job, copy)
            if other := control.duplicate_of(s, job):
                app.review_items = [
                    review_item(
                        f"you may already have applied to this role through another listing (#{other.id})", "duplicate"
                    )
                ]
                s.add(app)
                return transition(s, job, Status.REQUIRES_REVIEW, "possible duplicate application")
            mode = self._run_mode(config, job, app)
            if mode == "submit":
                control.check_quota(s)
            s.add(app)
            s.flush()
            app.attempts += 1
            transition(s, job, Status.PREPARING)
            app_id = app.id
        await self._guarded(internship_id, app_id, mode)

    async def do_assist(self, internship_id: int) -> None:
        with session_scope() as s:
            job = s.get(Internship, internship_id)
            if job is None or job.status not in (Status.REQUIRES_REVIEW, Status.ELIGIBLE, Status.FAILED):
                return
            if not has_display():
                why = "the agent runs on a machine without a screen: open the posting and apply there, then choose “I already applied”"
                if job.status != Status.REQUIRES_REVIEW:
                    return transition(s, job, Status.REQUIRES_REVIEW, why)
                job.status_reason = why
                record(s, "assist", f"{job.company}: {why}", level="warning", internship_id=job.id)
                return
            if other := control.duplicate_of(s, job):
                if job.status != Status.REQUIRES_REVIEW:
                    transition(s, job, Status.REQUIRES_REVIEW)
                job.status_reason = f"you may already have applied to this role through another listing (#{other.id})"
                return
            app = job.application or Application(internship_id=job.id, checkpoint={})
            s.add(app)
            s.flush()
            app.attempts += 1
            for step in (Status.QUEUED, Status.PREPARING):
                transition(s, job, step, "opening a browser window for you")
            app_id = app.id
        await self._guarded(internship_id, app_id, "assist")

    async def _guarded(self, internship_id: int, app_id: int, mode: RunMode) -> None:
        """Run the browser and translate every ending, including crashes, into a safe status."""
        try:
            outcome = await self._apply(internship_id, app_id, mode)
        except (Stopped, asyncio.CancelledError) as exc:
            with session_scope() as s:
                control.settle_interrupted(
                    s, s.get_one(Internship, internship_id), "stopped", assisted=mode == "assist"
                )
            if isinstance(exc, asyncio.CancelledError):
                raise
            raise Retry("stopped", counts=False) from exc
        except control.Deferred as exc:
            with session_scope() as s:
                transition(s, s.get_one(Internship, internship_id), Status.QUEUED, str(exc))
            raise
        except SiteDown as exc:
            later = mode != "assist"
            why = f"{exc}; " + ("trying again in two hours" if later else "try again in a few hours")
            with session_scope() as s:
                transition(
                    s, s.get_one(Internship, internship_id), Status.QUEUED if later else Status.REQUIRES_REVIEW, why
                )
            if later:
                raise control.Deferred(why, utcnow() + timedelta(hours=2)) from exc
            return
        except AIUnavailable as exc:
            with session_scope() as s:
                transition(s, s.get_one(Internship, internship_id), Status.QUEUED, "waiting for the AI model")
            raise Retry(str(exc), delay=timedelta(minutes=2), counts=False) from exc
        except Exception as exc:
            reason = str(exc).splitlines()[0][:300] if str(exc) else type(exc).__name__
            if isinstance(exc, PlaywrightError) and _GONE.search(reason):
                reason = "the browser closed while the form was being filled in"
            with session_scope() as s:
                job = s.get_one(Internship, internship_id)
                s.get_one(Application, app_id).last_error = f"{type(exc).__name__}: {reason}"
                record(s, "error", f"{job.company}: {reason}", level="error", internship_id=job.id)
                control.settle_interrupted(s, job, f"browser problem: {reason}"[:200])
                resumable = job.status == Status.QUEUED
            if resumable and mode != "assist" and isinstance(exc, PlaywrightError):
                raise Retry(reason) from exc
            if resumable:
                with session_scope() as s:
                    self._fail(s, s.get_one(Internship, internship_id), reason)
            return
        self._record_outcome(internship_id, app_id, outcome)

    @staticmethod
    def _fail(s: Session, job: Internship, reason: str) -> None:
        if job.status == Status.QUEUED:
            transition(s, job, Status.PREPARING)
        transition(s, job, Status.FAILED, reason)

    def exhausted(self, job: Job, reason: str) -> None:
        """Called when a job used all its attempts."""
        if job.kind != "apply":
            return
        with session_scope() as s:
            row = s.get(Internship, job.payload["internship_id"])
            if row and row.status == Status.QUEUED:
                self._fail(s, row, reason)

    async def _apply(self, internship_id: int, app_id: int, mode: RunMode) -> Outcome:
        with session_scope() as s:
            job = s.get_one(Internship, internship_id)
            config, profile = load_config(s), load_profile(s)
            approved = load_approved(s, job.company)
            resumes = list(s.scalars(select(Resume)))
            picked = select_resume(resumes, job.title, job.description)
            resume_bytes = get_blob(s, picked[0].blob_id)[0] if picked else None
            title, company, description = job.title, job.company, job.description
        ctx = Context(company, title, description, job.locations, config.matching.min_ai_confidence)
        made: dict[str, tuple[Upload, dict[str, Any]]] = {}

        resume: Upload | None = None
        if picked and resume_bytes:
            meta: dict[str, Any] = {"resume": picked[0].name, "why": picked[1]}
            resume = Upload(picked[0].filename, "application/pdf", resume_bytes)
            if config.submission.tailor_resume and (profile.experience or profile.projects):
                resume = Upload(
                    safe_filename(f"{profile.personal.full_name} resume"),
                    "application/pdf",
                    await tailor_resume(profile, title, description),
                )
                meta["tailored"] = True
            made["resume"] = (resume, meta)

        letter_text: list[str] = []
        letter_key = question_key("cover letter for this role " + title, company)

        async def cover_letter() -> tuple[str, Upload, bool]:
            stored = approved.get(letter_key)
            text = str(stored[2]) if stored else await write_cover_letter(self.ai, profile, ctx)
            upload = Upload(
                safe_filename(f"{profile.personal.full_name} cover letter"),
                "application/pdf",
                await letter_pdf(text, profile),
            )
            letter_text[:] = [text]
            made["cover_letter"] = (upload, {"text_sha256": hashlib.sha256(text.encode()).hexdigest()})
            return text, upload, stored is not None

        with session_scope() as s:
            s.get_one(Application, app_id).resume_id = picked[0].id if picked else None
            transition(s, s.get_one(Internship, internship_id), Status.APPLYING)
        resolver = Resolver(profile, approved, ctx, self.ai)
        plan = Plan(
            url=job.apply_url,
            mode=mode,
            profile=profile,
            resolver=resolver,
            resume=resume,
            cover_letter=cover_letter,
            cover_letter_mode=config.submission.cover_letter,
            review_generated=config.submission.review_generated_text,
            allow_account_creation=config.submission.allow_account_creation,
            assist_minutes=config.submission.assist_timeout_minutes,
        )
        hooks = _DbHooks(internship_id, app_id, mode == "assist")
        hidden = config.submission.headless and mode != "assist"
        try:
            try:
                outcome = await Runner(await self.browser(hidden), plan, hooks).run()
            except PlaywrightError as exc:
                if mode == "assist" or not _GONE.search(str(exc)) or hooks.submitting():
                    raise
                hooks.event("The browser closed unexpectedly. Starting over in a new one.", level="warning")
                outcome = await Runner(await self.browser(hidden), plan, hooks).run()
        except AIInvalid as exc:
            outcome = Outcome(
                "review",
                "the cover letter could not be written from verified facts",
                items=[review_item(str(exc)[:300], "ai")],
            )
        for record_ in outcome.answers:
            if record_["detail"] == "cover letter" and letter_text:
                record_["text"] = letter_text[0]  # so that approving freezes exactly what was shown
        with session_scope() as s:
            s.execute(delete(Document).where(Document.application_id == app_id))
            for kind, (upload, meta) in made.items():
                blob = put_blob(s, upload.data, upload.mime)
                s.add(
                    Document(
                        application_id=app_id,
                        kind=kind,
                        filename=upload.filename,
                        blob_id=blob.id,
                        sha256=blob.sha256,
                        meta=meta,
                    )
                )
            if resolver.used_approved:
                s.execute(
                    update(ApprovedAnswer)
                    .where(ApprovedAnswer.id.in_(resolver.used_approved))
                    .values(uses=ApprovedAnswer.uses + 1)
                )
        return outcome

    @staticmethod
    def _record_outcome(internship_id: int, app_id: int, outcome: Outcome) -> None:
        status = {
            "ready": Status.REQUIRES_REVIEW,
            "submitted": Status.SUBMITTED,
            "unconfirmed": Status.SUBMISSION_UNCONFIRMED,
            "review": Status.REQUIRES_REVIEW,
            "closed": Status.CLOSED,
            "failed": Status.FAILED,
        }[outcome.kind]
        with session_scope() as s:
            job, app = s.get_one(Internship, internship_id), s.get_one(Application, app_id)
            app.answers = outcome.answers
            app.review_items = outcome.items
            if outcome.kind == "ready":
                app.review_items = [review_item("ready to submit; check the answers and approve", "approval")]
            app.confirmation = outcome.evidence or None
            app.last_error = outcome.detail if outcome.kind == "failed" else None
            if outcome.kind == "submitted":
                app.submitted_at = utcnow()
                app.submitted_manually = outcome.evidence.get("method") == "assisted"
            shot = put_blob(s, outcome.screenshot, "image/jpeg").id if outcome.screenshot else None
            transition(s, job, status, outcome.detail)
            record(
                s,
                "application",
                f"{job.company}: {outcome.detail}",
                internship_id=job.id,
                screenshot_id=shot,
                level="warning" if outcome.kind in ("unconfirmed", "failed") else "info",
            )

    # -- housekeeping ------------------------------------------------------------------------------

    async def do_mail(self) -> None:
        from internagent.mail.sync import sync_mail

        await sync_mail()

    async def do_maintenance(self) -> None:
        with session_scope() as s:
            keep = load_config(s).retention
        await asyncio.to_thread(backup, keep.backup_keep)
        now = utcnow()
        with session_scope() as s:
            s.execute(delete(Event).where(Event.ts < now - timedelta(days=keep.events_days)))
            old = now - timedelta(days=keep.screenshots_days)
            s.execute(
                update(Event)
                .where(Event.screenshot_id.in_(select(Blob.id).where(Blob.mime == "image/jpeg", Blob.created_at < old)))
                .values(screenshot_id=None)
            )
            s.execute(delete(Blob).where(Blob.mime == "image/jpeg", Blob.created_at < old))
            used = select(Document.blob_id).union(select(Resume.blob_id))
            s.execute(
                delete(Blob).where(
                    Blob.mime == "application/pdf", Blob.id.not_in(used), Blob.created_at < now - timedelta(days=1)
                )
            )
            control.release_copies(s)
            s.execute(delete(Job).where(Job.state.in_(["done", "dead"]), Job.finished_at < now - timedelta(days=14)))
            s.execute(delete(AICache).where(AICache.created_at < now - timedelta(days=90)))
            # The row stays so the listing is not rediscovered as new; only its bulk is dropped.
            s.execute(
                update(Internship)
                .where(
                    Internship.status.in_([Status.REJECTED, Status.CLOSED]),
                    Internship.status_changed_at < now - timedelta(days=keep.rejected_days),
                )
                .values(description="", evaluation=None)
            )


class _DbHooks:
    def __init__(self, internship_id: int, app_id: int, assisted: bool):
        self.internship_id, self.app_id, self.assisted = internship_id, app_id, assisted

    def submitting(self) -> bool:
        with session_scope() as s:
            return s.get_one(Application, self.app_id).submit_started_at is not None

    def check_alive(self) -> None:
        if control.agent_state() == AgentState.STOPPED:
            raise Stopped

    def authorize_submit(self, url: str) -> None:
        control.authorize_submit(self.app_id, url, assisted=self.assisted)

    def clear_submit_marker(self) -> None:
        control.clear_submit_marker(self.app_id)

    def checkpoint(self, data: dict[str, Any]) -> None:
        with session_scope() as s:
            s.get_one(Application, self.app_id).checkpoint = data | {"at": utcnow().isoformat()}

    def event(self, message: str, screenshot: bytes | None = None, level: str = "info") -> None:
        with session_scope() as s:
            shot = put_blob(s, screenshot, "image/jpeg").id if screenshot else None
            record(s, "browser", message, internship_id=self.internship_id, screenshot_id=shot, level=level)

    def get_account(self, host: str) -> dict[str, Any] | None:
        with session_scope() as s:
            row = s.get(PortalAccount, host)
            return (
                {"username": row.username, "password": row.password, "storage_state": row.storage_state}
                if row
                else None
            )

    def save_account(self, host: str, username: str, password: str) -> None:
        with session_scope() as s:
            s.merge(PortalAccount(host=host, username=username, password=password))

    def save_session(self, host: str, state: Any) -> None:
        with session_scope() as s:
            if row := s.get(PortalAccount, host):
                row.storage_state = state
