"""Numbers for the overview page. All computed from stored rows, nothing is estimated."""

from __future__ import annotations

from collections import Counter, defaultdict
from datetime import timedelta
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from internagent.config import load_config
from internagent.db.models import AIUsage, Application, Event, Internship, Job, Source, Status, Worker, utcnow
from internagent.pipeline.control import submissions_today
from internagent.profile.service import load_profile
from internagent.settings import get_settings

S = Status
RESPONSES = {S.INTERVIEW, S.ASSESSMENT, S.OFFER, S.EMPLOYER_REJECTED}


def _rate(part: int, whole: int) -> float | None:
    return round(100 * part / whole, 1) if whole else None


def overview(s: Session) -> dict[str, Any]:
    config = load_config(s)
    by_status: dict[str, int] = {}
    for key, n in s.execute(select(Internship.status, func.count()).group_by(Internship.status)):
        by_status[key] = n
    sent = set(s.scalars(select(Application.internship_id).where(Application.submitted_at.is_not(None))))
    reached: dict[int, set[str]] = defaultdict(set)
    for sent_id, status in s.execute(select(Internship.id, Internship.status).where(Internship.id.in_(sent))):
        reached[sent_id].add(status)
    for event_job, data in s.execute(
        select(Event.internship_id, Event.data).where(Event.kind == "status", Event.internship_id.in_(sent))
    ):
        reached[event_job or 0].add((data or {}).get("to", ""))
    got = Counter(x for states in reached.values() for x in states)
    failed = by_status.get(S.FAILED, 0) + by_status.get(S.SUBMISSION_UNCONFIRMED, 0)
    # Uncertain matches can number in the hundreds. They are offered separately and do not count as waiting work.
    maybe = (
        s.scalar(
            select(func.count())
            .select_from(Internship)
            .outerjoin(Application)
            .where(Internship.status == S.REQUIRES_REVIEW, Application.id.is_(None))
        )
        or 0
    )
    month = utcnow().replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    calls = s.execute(
        select(
            AIUsage.model,
            func.count(),
            func.sum(AIUsage.input_tokens),
            func.sum(AIUsage.output_tokens),
            func.sum(AIUsage.cost_usd),
        )
        .where(AIUsage.ts >= month, AIUsage.outcome != "cached")
        .group_by(AIUsage.model)
    ).all()
    cached = s.scalar(select(func.count()).select_from(AIUsage).where(AIUsage.ts >= month, AIUsage.outcome == "cached"))
    return {
        "mode": config.mode,
        "agent_state": config.agent_state,
        "real_submissions": get_settings().allow_real_submissions,
        "totals": {
            "discovered": sum(by_status.values()),
            "eligible": s.scalar(select(func.count()).select_from(Internship).where(Internship.ever_eligible)) or 0,
            "submitted": len(sent),
            "review": by_status.get(S.REQUIRES_REVIEW, 0) + by_status.get(S.SUBMISSION_UNCONFIRMED, 0) - maybe,
            "maybe": maybe,
            "failed": by_status.get(S.FAILED, 0),
            "interviews": got[S.INTERVIEW],
            "offers": got[S.OFFER],
        },
        "by_status": by_status,
        "rates": {
            "submission": _rate(len(sent), len(sent) + failed),
            "response": _rate(sum(1 for v in reached.values() if v & RESPONSES), len(sent)),
            "interview": _rate(got[S.INTERVIEW], len(sent)),
            "offer": _rate(got[S.OFFER], len(sent)),
        },
        "activity": activity(s),
        "today": {"submitted": submissions_today(s), "limit": config.submission.daily_limit},
        "ai": {
            "budget_usd": config.ai.monthly_budget_usd,
            "cost_usd": round(sum(c[4] or 0 for c in calls), 4),
            "cached": cached or 0,
            "models": [
                {"model": m, "calls": n, "input_tokens": i or 0, "output_tokens": o or 0, "cost_usd": round(c or 0, 4)}
                for m, n, i, o, c in calls
            ],
        },
        "workers": workers(s),
        "queue": [
            {"kind": k, "state": st, "count": n}
            for k, st, n in s.execute(
                select(Job.kind, Job.state, func.count())
                .where(Job.state.in_(["queued", "running"]))
                .group_by(Job.kind, Job.state)
            )
        ],
        "setup": {
            "profile_missing": load_profile(s).missing_essentials(),
            "undecided": load_profile(s).undecided(),
            "wanted": bool((prefs := load_profile(s).preferences).role_keywords or prefs.description.strip()),
            "finding": load_config(s).discovery.find_employers,
            "sources": s.scalar(select(func.count()).select_from(Source).where(Source.enabled)) or 0,
        },
    }


def activity(s: Session, days: int = 30) -> list[dict[str, Any]]:
    today = utcnow().astimezone().date()
    since = utcnow() - timedelta(days=days)
    found = Counter(
        t.astimezone().date()
        for t in s.scalars(select(Internship.discovered_at).where(Internship.discovered_at >= since))
    )
    sent = Counter(
        t.astimezone().date()
        for t in s.scalars(select(Application.submitted_at).where(Application.submitted_at >= since))
        if t
    )
    span = [today - timedelta(days=n) for n in reversed(range(days))]
    return [{"day": d.isoformat(), "discovered": found[d], "submitted": sent[d]} for d in span]


def workers(s: Session) -> list[dict[str, Any]]:
    fresh = utcnow() - timedelta(seconds=45)
    rows = list(s.scalars(select(Worker).where(Worker.heartbeat_at > fresh)))
    ids = {t["internship_id"] for w in rows for t in w.current if "internship_id" in t}
    names = {
        i: f"{c}: {t}"
        for i, c, t in s.execute(
            select(Internship.id, Internship.company, Internship.title).where(Internship.id.in_(ids))
        )
    }
    return [
        {
            "id": w.id,
            "started_at": w.started_at,
            "tasks": [
                {
                    "kind": t["kind"],
                    "label": names.get(t.get("internship_id", 0), ""),
                    "internship_id": t.get("internship_id"),
                }
                for t in w.current
            ],
        }
        for w in rows
    ]
