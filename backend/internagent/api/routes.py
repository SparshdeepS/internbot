"""Dashboard endpoints. Thin: rules live in the pipeline, profile and config modules."""

from __future__ import annotations

from datetime import timedelta
from typing import Any, Literal
from urllib.parse import quote

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, Request, Response, UploadFile
from fastapi.responses import RedirectResponse
from pydantic import BaseModel, Field
from sqlalchemy import String, cast, func, or_, select, update
from sqlalchemy.orm import Session, object_session

from internagent.ai.providers import ProviderError, build_provider
from internagent.ai.service import AIInvalid, AIService, AIUnavailable
from internagent.answers.resolver import question_key, save_approved
from internagent.api import security
from internagent.api.stats import overview
from internagent.blobs import get_blob
from internagent.config import (
    SECRET_NAMES,
    AgentState,
    AppConfig,
    get_secret,
    load_config,
    put_secret,
    put_setting,
    save_config,
)
from internagent.db.models import (
    Application,
    ApprovedAnswer,
    Document,
    Event,
    Internship,
    Job,
    MailMessage,
    PortalAccount,
    Resume,
    Sighting,
    Source,
    Status,
    utcnow,
)
from internagent.db.session import session_scope
from internagent.discovery.adapters import ADAPTERS, source_from_url
from internagent.documents.resumes import add_resume
from internagent.events import record
from internagent.mail import oauth
from internagent.matching.wishes import title_words
from internagent.pipeline import control, review
from internagent.pipeline.queue import enqueue
from internagent.profile.resume_parser import extract_text, suggest_profile
from internagent.profile.schema import ProfileData
from internagent.profile.service import load_profile, save_profile
from internagent.security.urls import assert_safe_url

router = APIRouter(prefix="/api")


def db():
    with session_scope() as s:
        yield s


# "function" scope commits before the response is sent, so a 204 always means the change is stored.
DB = Depends(db, scope="function")


def _session(row: Internship) -> Session:
    session = object_session(row)
    assert session is not None
    return session


def _get(s: Session, model: type, id_: Any) -> Any:
    row = s.get(model, id_)
    if row is None:
        raise HTTPException(404, "Not found.")
    return row


# --- session ---------------------------------------------------------------------------------------


class Login(BaseModel):
    token: str = Field(max_length=500)


@router.get("/health")
def health(s: Session = DB) -> dict[str, str]:
    s.scalar(select(1))
    return {"status": "ok"}


@router.post("/login", status_code=204)
def login(body: Login, response: Response) -> None:
    security.login(body.token, response)


@router.post("/logout", status_code=204)
def logout(response: Response) -> None:
    security.logout(response)


@router.get("/session")
def session(request: Request) -> dict[str, bool]:
    return {"authenticated": security.is_authenticated(request)}


# --- overview, control, log -------------------------------------------------------------------------


@router.get("/overview")
def get_overview(s: Session = DB) -> dict[str, Any]:
    return overview(s)


@router.post("/agent/{action}", status_code=204)
def control_agent(action: Literal["start", "pause", "stop"], s: Session = DB) -> None:
    states = {"start": AgentState.RUNNING, "pause": AgentState.PAUSED, "stop": AgentState.STOPPED}
    if action == "start" and (missing := load_profile(s).missing_essentials()):
        raise HTTPException(409, f"Complete your profile first: {', '.join(missing)}.")
    control.set_state(s, states[action])


class Automation(BaseModel):
    fill: bool
    submit: bool


@router.put("/automation", status_code=204)
def set_automation(body: Automation, s: Session = DB) -> None:
    control.set_automation(s, fill=body.fill or body.submit, submit=body.submit)


@router.get("/events")
def events(
    after: int = 0,
    level: str = "",
    kind: str = "",
    q: str = "",
    limit: int = Query(100, ge=1, le=500),
    s: Session = DB,
) -> list[dict[str, Any]]:
    """Newest first. With `after`, only events newer than that ID."""
    stmt = select(Event).where(Event.id > after).order_by(Event.id.desc()).limit(limit)
    if level:
        stmt = stmt.where(Event.level.in_(level.split(",")))
    if kind:
        stmt = stmt.where(Event.kind == kind)
    if q:
        stmt = stmt.where(Event.message.icontains(q, autoescape=True))
    return [_event(e) for e in s.scalars(stmt)]


def _event(e: Event) -> dict[str, Any]:
    return {
        "id": e.id,
        "ts": e.ts,
        "level": e.level,
        "kind": e.kind,
        "message": e.message,
        "internship_id": e.internship_id,
        "screenshot_id": e.screenshot_id,
    }


# --- internships ------------------------------------------------------------------------------------


def _brief(j: Internship) -> dict[str, Any]:
    return {
        "id": j.id,
        "company": j.company,
        "title": j.title,
        "locations": j.locations,
        "remote": j.remote,
        "platform": j.platform,
        "status": j.status,
        "status_reason": j.status_reason,
        "score": j.score,
        "compensation": j.compensation,
        "terms": j.terms,
        "posted_at": j.posted_at,
        "discovered_at": j.discovered_at,
        "status_changed_at": j.status_changed_at,
        "can_submit": control.may_submit(j.apply_url or j.url, load_config(_session(j))),
    }


SORTS: dict[str, tuple[Any, ...]] = {
    "newest": (Internship.posted_at.desc().nulls_last(), Internship.id.desc()),
    "score": (Internship.score.desc().nulls_last(), Internship.posted_at.desc().nulls_last()),
    "updated": (Internship.status_changed_at.desc(),),
    "company": (Internship.company, Internship.title),
}


@router.get("/internships")
def internships(
    status: str = "",
    platform: str = "",
    q: str = "",
    min_score: float | None = None,
    sort: Literal["newest", "score", "updated", "company"] = "newest",
    page: int = Query(1, ge=1),
    size: int = Query(50, ge=1, le=200),
    s: Session = DB,
) -> dict[str, Any]:
    stmt = select(Internship)
    if status:
        stmt = stmt.where(Internship.status.in_(status.split(",")))
    if platform:
        stmt = stmt.where(Internship.platform == platform)
    if min_score is not None:
        stmt = stmt.where(Internship.score >= min_score)
    for word in q.split()[:6]:
        stmt = stmt.where(
            or_(
                Internship.company.icontains(word, autoescape=True),
                Internship.title.icontains(word, autoescape=True),
                cast(Internship.locations, String).icontains(word, autoescape=True),
            )
        )
    total = s.scalar(select(func.count()).select_from(stmt.subquery())) or 0
    rows = s.scalars(stmt.order_by(*SORTS[sort]).offset((page - 1) * size).limit(size))
    platforms = list(s.scalars(select(Internship.platform).distinct().order_by(Internship.platform)))
    return {"total": total, "items": [_brief(j) for j in rows], "platforms": platforms}


@router.get("/internships/{id_}")
def internship(id_: int, s: Session = DB) -> dict[str, Any]:
    j: Internship = _get(s, Internship, id_)
    app = j.application
    log = s.scalars(select(Event).where(Event.internship_id == id_).order_by(Event.id.desc()).limit(200))
    mails = s.scalars(select(MailMessage).where(MailMessage.internship_id == id_).order_by(MailMessage.id.desc()))
    return _brief(j) | {
        "url": j.url,
        "apply_url": j.apply_url,
        "description": j.description,
        "evaluation": j.evaluation,
        "untrusted_flags": j.untrusted_flags,
        "application": _application(app, s) if app else None,
        "sources": [
            {"platform": p, "token": t, "url": u}
            for p, t, u in s.execute(
                select(Source.platform, Source.token, Sighting.url)
                .join(Sighting, Sighting.source_id == Source.id)
                .where(Sighting.internship_id == id_)
            )
        ],
        "events": [_event(e) for e in log],
        "emails": [
            {"received_at": m.received_at, "sender": m.sender, "subject": m.subject, "category": m.category}
            for m in mails
        ],
    }


def _application(app: Application, s: Session) -> dict[str, Any]:
    resume = s.get(Resume, app.resume_id) if app.resume_id else None
    return {
        "attempts": app.attempts,
        "answers": app.answers or [],
        "review_items": app.review_items or [],
        "confirmation": app.confirmation,
        "last_error": app.last_error,
        "approved": app.user_approved,
        "created_at": app.created_at,
        "submit_started_at": app.submit_started_at,
        "submitted_at": app.submitted_at,
        "submitted_manually": app.submitted_manually,
        "resume": resume.name if resume else None,
        "documents": [{"id": d.id, "kind": d.kind, "filename": d.filename, "sha256": d.sha256} for d in app.documents],
    }


class Action(BaseModel):
    action: str = Field(max_length=40)


@router.post("/internships/{id_}/actions", status_code=204)
def internship_action(id_: int, body: Action, s: Session = DB) -> None:
    review.act(s, _get(s, Internship, id_), body.action)


class Answers(BaseModel):
    answers: list[review.ItemAnswer] = Field(max_length=100)


@router.post("/internships/{id_}/answers", status_code=204)
def internship_answers(id_: int, body: Answers, s: Session = DB) -> None:
    review.answer(s, _get(s, Internship, id_), body.answers)


@router.get("/review")
def review_queue(maybe: bool = False, s: Session = DB) -> list[dict[str, Any]]:
    """Applications that wait for the applicant, or with `maybe`, matches that are not certain enough to prepare."""
    rows = s.scalars(
        select(Internship)
        .outerjoin(Application)
        .where(
            Internship.status.in_([Status.REQUIRES_REVIEW, Status.SUBMISSION_UNCONFIRMED]),
            Application.id.is_(None) if maybe else Application.id.is_not(None),
        )
        .order_by(
            (Internship.status == Status.SUBMISSION_UNCONFIRMED).desc(),
            Internship.score.desc().nulls_last(),
            Internship.status_changed_at.desc(),
        )
        .limit(200)
    )
    return [_brief(j) | {"application": _application(j.application, s) if j.application else None} for j in rows]


# --- files ------------------------------------------------------------------------------------------


def _pdf(data: bytes, filename: str) -> Response:
    return Response(
        data,
        media_type="application/pdf",
        headers={"Content-Disposition": f"inline; filename*=UTF-8''{quote(filename)}"},
    )


@router.get("/documents/{id_}")
def document(id_: int, s: Session = DB) -> Response:
    d = _get(s, Document, id_)
    return _pdf(get_blob(s, d.blob_id)[0], d.filename)


@router.get("/screenshots/{id_}")
def screenshot(id_: int, s: Session = DB) -> Response:
    if not s.scalar(select(Event.id).where(Event.screenshot_id == id_).limit(1)):
        raise HTTPException(404, "Not found.")
    data, mime = get_blob(s, id_)
    return Response(data, media_type=mime)


# --- profile, résumés, approved answers -------------------------------------------------------------


@router.get("/profile")
def get_profile(s: Session = DB) -> dict[str, Any]:
    data = load_profile(s)
    return {
        "profile": data.model_dump(mode="json"),
        "missing": data.missing_essentials(),
        "empty": data.empty_details(),
        "undecided": data.undecided(),
    }


@router.put("/profile")
def put_profile(body: ProfileData, s: Session = DB) -> dict[str, Any]:
    before = load_profile(s)
    save_profile(s, body)
    record(s, "profile", "Profile updated")
    deciding = ("preferences", "education", "work_authorization")
    if any(getattr(before, k) != getattr(body, k) for k in deciding) and (n := control.judge_again(s)):
        record(s, "profile", f"What you want has changed: {n} internships will be judged again")
    return {"missing": body.missing_essentials()}


class Wish(BaseModel):
    text: str = Field(min_length=3, max_length=2000)


@router.post("/profile/title-words")
async def suggest_title_words(body: Wish) -> dict[str, list[str]]:
    """Words for the title filter, suggested from the applicant's description. They confirm them in the form."""
    try:
        return {"words": await title_words(AIService(), body.text)}
    except (AIUnavailable, AIInvalid) as exc:
        raise HTTPException(503, f"The AI model could not suggest words: {exc}") from exc


def _read(upload: UploadFile) -> bytes:
    data = upload.file.read(security.MAX_BODY + 1)
    if len(data) > 8 * 1024 * 1024:
        raise HTTPException(413, "The PDF must be under 8 MB.")
    if not data.startswith(b"%PDF-"):
        raise HTTPException(422, "Upload a PDF file.")
    return data


@router.post("/profile/parse")
def parse_resume(file: UploadFile = File()) -> dict[str, Any]:
    """Suggestions only. Nothing is saved until the applicant confirms them in the profile form."""
    return suggest_profile(extract_text(_read(file))).model_dump(mode="json")


@router.get("/resumes")
def resumes(s: Session = DB) -> list[dict[str, Any]]:
    return [
        {
            "id": r.id,
            "name": r.name,
            "filename": r.filename,
            "keywords": r.keywords,
            "is_default": r.is_default,
            "created_at": r.created_at,
        }
        for r in s.scalars(select(Resume).order_by(Resume.id))
    ]


@router.post("/resumes", status_code=201)
def upload_resume(
    file: UploadFile = File(),
    name: str = Form(max_length=200),
    keywords: str = Form("", max_length=1000),
    s: Session = DB,
) -> dict[str, int]:
    words = [w.strip() for w in keywords.split(",") if w.strip()]
    row = add_resume(s, name.strip() or "Résumé", file.filename or "resume.pdf", _read(file), words)
    return {"id": row.id}


class ResumePatch(BaseModel):
    name: str | None = Field(None, min_length=1, max_length=200)
    keywords: list[str] | None = None
    is_default: Literal[True] | None = None


@router.patch("/resumes/{id_}", status_code=204)
def patch_resume(id_: int, body: ResumePatch, s: Session = DB) -> None:
    row = _get(s, Resume, id_)
    if body.is_default:
        s.execute(update(Resume).values(is_default=False))
        s.refresh(row)
        row.is_default = True
    if body.name:
        row.name = body.name
    if body.keywords is not None:
        row.keywords = body.keywords


@router.get("/resumes/{id_}/file")
def resume_file(id_: int, s: Session = DB) -> Response:
    row = _get(s, Resume, id_)
    return _pdf(get_blob(s, row.blob_id)[0], row.filename)


@router.delete("/resumes/{id_}", status_code=204)
def delete_resume(id_: int, s: Session = DB) -> None:
    row = _get(s, Resume, id_)
    was_default = row.is_default
    s.delete(row)
    s.flush()
    if was_default and (other := s.scalar(select(Resume).order_by(Resume.id).limit(1))):
        other.is_default = True


@router.get("/answers")
def approved_answers(s: Session = DB) -> list[dict[str, Any]]:
    return [
        {
            "id": a.id,
            "question": a.question,
            "answer": a.answer,
            "company": a.company_key,
            "uses": a.uses,
            "updated_at": a.updated_at,
        }
        for a in s.scalars(select(ApprovedAnswer).order_by(ApprovedAnswer.updated_at.desc()))
    ]


class AnswerIn(BaseModel):
    question: str = Field(min_length=3, max_length=1000)
    answer: str | bool | list[str]


@router.post("/answers", status_code=201)
def add_answer(body: AnswerIn, s: Session = DB) -> dict[str, int]:
    return {"id": save_approved(s, body.question, body.answer).id}


@router.put("/answers/{id_}", status_code=204)
def edit_answer(id_: int, body: AnswerIn, s: Session = DB) -> None:
    row = _get(s, ApprovedAnswer, id_)
    if body.question != row.question:
        row.question, row.question_key = body.question, question_key(body.question)
    row.answer, row.updated_at = body.answer, utcnow()


@router.delete("/answers/{id_}", status_code=204)
def delete_answer(id_: int, s: Session = DB) -> None:
    s.delete(_get(s, ApprovedAnswer, id_))


# --- sources ----------------------------------------------------------------------------------------


@router.get("/sources")
def sources(s: Session = DB) -> list[dict[str, Any]]:
    counts = {k: n for k, n in s.execute(select(Sighting.source_id, func.count()).group_by(Sighting.source_id))}
    return [
        {
            "id": x.id,
            "platform": x.platform,
            "token": x.token,
            "company": x.company,
            "enabled": x.enabled,
            "watchlisted": x.watchlisted,
            "interval_minutes": x.interval_minutes,
            "last_run_at": x.last_run_at,
            "last_success_at": x.last_success_at,
            "last_error": x.last_error,
            "listings": counts.get(x.id, 0),
        }
        for x in s.scalars(
            select(Source).where(or_(~Source.found, Source.watchlisted)).order_by(Source.watchlisted.desc(), Source.id)
        )
    ]


@router.get("/employers")
def employers(q: str = Query("", max_length=100), s: Session = DB) -> dict[str, Any]:
    """Employers the agent found by itself, with progress. The list is searched, never sent whole."""
    config = load_config(s).discovery
    boards = select(Source).where(Source.found, Source.platform != "github").subquery()
    since = utcnow() - timedelta(hours=config.employer_interval_hours)
    total, active, checked = s.execute(
        select(
            func.count(),
            func.count().filter(boards.c.enabled),
            func.count().filter(boards.c.enabled, boards.c.last_run_at > since),
        ).select_from(boards)
    ).one()
    found = s.scalar(
        select(func.count(func.distinct(Sighting.internship_id)))
        .join(Source, Source.id == Sighting.source_id)
        .where(Source.found)
    )
    counts = select(Sighting.source_id, func.count().label("n")).group_by(Sighting.source_id).subquery()
    rows = (
        select(Source, func.coalesce(counts.c.n, 0))
        .outerjoin(counts, counts.c.source_id == Source.id)
        .where(Source.found, Source.platform != "github")
        .order_by(func.coalesce(counts.c.n, 0).desc(), Source.id)
        .limit(25)
    )
    if q.strip():
        text = f"%{q.strip().lower()}%"
        rows = rows.where(or_(func.lower(Source.company).like(text), func.lower(Source.token).like(text)))
    return {
        "enabled": config.find_employers,
        "total": total,
        "active": active,
        "checked": checked,
        "internships": found or 0,
        "interval_hours": config.employer_interval_hours,
        "items": [
            {
                "id": x.id,
                "platform": x.platform,
                "token": x.token,
                "company": x.company,
                "enabled": x.enabled,
                "watchlisted": x.watchlisted,
                "last_run_at": x.last_run_at,
                "last_error": x.last_error,
                "listings": n,
            }
            for x, n in s.execute(rows)
        ],
    }


class EmployersIn(BaseModel):
    enabled: bool


@router.put("/employers", status_code=204)
def set_employers(body: EmployersIn, s: Session = DB) -> None:
    config = load_config(s)
    config.discovery.find_employers = body.enabled
    save_config(s, config)
    if body.enabled:
        put_setting(s, "last_find", 0)  # look right away


class SourceIn(BaseModel):
    url: str = Field(min_length=3, max_length=500)
    company: str = Field("", max_length=200)
    watchlisted: bool = False
    interval_minutes: int | None = Field(None, ge=5, le=10080)


@router.post("/sources", status_code=201)
async def add_source(body: SourceIn) -> dict[str, Any]:
    platform, token = source_from_url(body.url)
    if platform not in ADAPTERS:
        raise HTTPException(422, "That address is not supported.")
    if token.startswith("http"):
        await assert_safe_url(token)
    with session_scope() as s:
        row = s.scalar(select(Source).where(Source.platform == platform, func.lower(Source.token) == token.lower()))
        if row and row.found:  # the agent knew it; now it is the applicant's own
            row.found, row.enabled, row.watchlisted = False, True, body.watchlisted
            row.company, row.interval_minutes = body.company or row.company, body.interval_minutes
            return {"id": row.id, "platform": platform, "token": row.token}
        if row:
            raise HTTPException(409, "That source is already listed.")
        row = Source(
            platform=platform,
            token=token,
            company=body.company,
            watchlisted=body.watchlisted,
            interval_minutes=body.interval_minutes,
            options={},
        )
        s.add(row)
        s.flush()
        return {"id": row.id, "platform": platform, "token": token}


class SourcePatch(BaseModel):
    company: str | None = Field(None, max_length=200)
    enabled: bool | None = None
    watchlisted: bool | None = None
    interval_minutes: int | None = Field(None, ge=5, le=10080)


@router.patch("/sources/{id_}", status_code=204)
def patch_source(id_: int, body: SourcePatch, s: Session = DB) -> None:
    row = _get(s, Source, id_)
    for name in body.model_fields_set:
        value = getattr(body, name)
        if value is not None or name == "interval_minutes":
            setattr(row, name, value)


@router.post("/sources/{id_}/run", status_code=204)
def run_source_now(id_: int, s: Session = DB) -> None:
    _get(s, Source, id_)
    if load_config(s).agent_state != AgentState.RUNNING:
        raise HTTPException(409, "Start the agent first.")
    enqueue(s, "discover", {"source_id": id_}, key=f"discover:{id_}", priority=5, max_attempts=3, expedite=True)


@router.delete("/sources/{id_}", status_code=204)
def delete_source(id_: int, s: Session = DB) -> None:
    row = _get(s, Source, id_)
    if row.found:
        row.enabled = row.watchlisted = False  # kept, so the agent does not find it again
    else:
        s.delete(row)


# --- configuration ----------------------------------------------------------------------------------


@router.get("/config")
def get_config(s: Session = DB) -> dict[str, Any]:
    return {
        "config": load_config(s).model_dump(mode="json"),
        "secrets": {name: get_secret(s, name) is not None for name in SECRET_NAMES},
        "accounts": [
            {"host": a.host, "username": a.username}
            for a in s.scalars(select(PortalAccount).order_by(PortalAccount.host))
        ],
    }


@router.put("/config", status_code=204)
def put_config(body: AppConfig, s: Session = DB) -> None:
    # These have their own switches, so an old settings page that is saved later cannot turn them back on.
    now = load_config(s)
    body.agent_state, body.mode, body.submission.auto_submit = now.agent_state, now.mode, now.submission.auto_submit
    save_config(s, body)
    # Limits may have changed: let deferred applications look again.
    s.execute(update(Job).where(Job.kind == "apply", Job.state == "queued").values(run_at=utcnow()))
    record(s, "control", "Settings updated")


class SecretIn(BaseModel):
    value: str = Field("", max_length=5000)


@router.put("/secrets/{name}", status_code=204)
def set_secret(name: str, body: SecretIn, s: Session = DB) -> None:
    if name not in SECRET_NAMES or name == "mail_tokens":
        raise HTTPException(404, "Not found.")
    put_secret(s, name, body.value.strip() or None)


@router.delete("/accounts/{host}", status_code=204)
def delete_account(host: str, s: Session = DB) -> None:
    s.delete(_get(s, PortalAccount, host))


@router.post("/ai/test")
async def test_ai(which: Literal["primary", "fallback"] = "primary") -> dict[str, Any]:
    with session_scope() as s:
        cfg = getattr(load_config(s).ai, which)
        key = get_secret(s, f"ai_{which}_key")
    if cfg is None:
        raise HTTPException(409, "No fallback model is configured.")
    try:
        return {"ok": True, "detail": await build_provider(cfg, key).health()}
    except ProviderError as exc:
        return {"ok": False, "detail": str(exc)}


# --- email ------------------------------------------------------------------------------------------


@router.post("/mail/connect")
def mail_connect(request: Request, s: Session = DB) -> dict[str, str]:
    try:
        return {"url": oauth.authorization_url(s, str(request.url_for("mail_callback")))}
    except oauth.MailError as exc:
        raise HTTPException(409, str(exc)) from exc


@router.get("/mail/callback")
async def mail_callback(state: str = "", code: str = "", error: str = "") -> RedirectResponse:
    """Reached by redirect from the mail provider, so the strict cookie is absent. `state` authenticates it."""
    if error or not code:
        return RedirectResponse("/#/settings?mail=declined", 303)
    try:
        await oauth.complete(code, state)
    except oauth.MailError:
        return RedirectResponse("/#/settings?mail=failed", 303)
    return RedirectResponse("/#/settings?mail=connected", 303)


@router.post("/mail/disconnect", status_code=204)
def mail_disconnect(s: Session = DB) -> None:
    put_secret(s, "mail_tokens", None)


@router.post("/mail/sync", status_code=204)
def mail_sync(s: Session = DB) -> None:
    enqueue(s, "mail", key="mail", priority=5, max_attempts=3, expedite=True)
