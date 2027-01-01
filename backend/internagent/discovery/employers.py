"""Finds employers by itself.

Community lists link to thousands of postings. Each link names the employer's own job board, which has a public feed.
Reading that feed directly finds roles the lists never mention, and finds them earlier.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable

from sqlalchemy import select
from sqlalchemy.orm import Session

from internagent.config import load_config
from internagent.db.models import Internship, Source
from internagent.db.session import session_scope
from internagent.discovery.adapters import ADAPTERS, GitHubRepo
from internagent.discovery.http import FetchError, PoliteClient
from internagent.discovery.normalize import parse_job_url
from internagent.events import record

LIST_INTERVAL_MINUTES = 120


def add_boards(session: Session, postings: Iterable[tuple[str, str, int]]) -> int:
    """Store the boards behind (url, company, weight). The busiest employers come first, so they are read first."""
    weight: Counter[tuple[str, str]] = Counter()
    names: dict[tuple[str, str], tuple[str, str]] = {}
    for url, company, points in postings:
        ref = parse_job_url(url)
        if ref is None or not ref.board:
            continue
        key = (ref.platform, ref.board.lower())
        names.setdefault(key, (ref.board, company))
        weight[key] += points
    known = {(p, t.lower()) for p, t in session.execute(select(Source.platform, Source.token))}
    added = 0
    for key, _ in weight.most_common():
        if key in known:
            continue  # also covers boards the applicant switched off
        board, company = names[key]
        if len(board) > 500:
            continue
        session.add(Source(platform=key[0], token=board, company=company.strip()[:200], found=True, options={}))
        added += 1
    session.flush()
    return added


async def find_employers(client: PoliteClient) -> int:
    with session_scope() as s:
        config = load_config(s)
    if not config.discovery.find_employers:
        return 0
    github = ADAPTERS["github"]
    assert isinstance(github, GitHubRepo)
    rpm = config.platform("github").requests_per_minute
    postings: list[tuple[str, str, int]] = []
    problems: list[FetchError] = []
    lists = list(dict.fromkeys([*config.discovery.internship_lists, *config.discovery.employer_lists]))
    for token in lists:
        try:
            rows = await github.rows(token, client, rpm) or []
        except FetchError as exc:
            problems.append(exc)
            with session_scope() as s:
                record(s, "discovery", f"Could not read the list {token}: {exc}", level="warning")
            continue
        # An open role says more about an employer than one that was filled last year.
        postings += [
            (str(r.get("url") or ""), str(r.get("company_name") or ""), 20 if r.get("active") else 1)
            for r in rows
            if isinstance(r, dict)
        ]
    with session_scope() as s:
        for token in config.discovery.internship_lists:
            if not s.scalar(select(Source.id).where(Source.platform == "github", Source.token == token)):
                s.add(
                    Source(
                        platform="github",
                        token=token,
                        found=True,
                        interval_minutes=LIST_INTERVAL_MINUTES,
                        options={},
                    )
                )
        postings += [(u, c, 1) for u, c in s.execute(select(Internship.apply_url, Internship.company))]
        added = add_boards(s, postings)
        if added:
            record(s, "discovery", f"Found {added} new employer job boards to check")
    if problems and len(problems) == len(lists):
        raise problems[0]
    return added
