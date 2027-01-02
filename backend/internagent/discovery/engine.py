"""Runs adapters and merges listings into internships."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from internagent.config import AppConfig, load_config
from internagent.db.models import Internship, Sighting, Source, Status, utcnow
from internagent.db.session import session_scope
from internagent.discovery.adapters import ADAPTERS, CareerPage, FetchResult, Listing
from internagent.discovery.http import FetchError, NotFound, PoliteClient, RobotsDisallowed
from internagent.discovery.normalize import (
    canonical_key,
    company_key,
    extract_compensation,
    extract_terms,
    is_internship,
    locations_overlap,
    parse_job_url,
    title_key,
)
from internagent.events import record, transition
from internagent.security.untrusted import scan_injection

CLOSABLE = {
    Status.DISCOVERED,
    Status.EVALUATING,
    Status.ELIGIBLE,
    Status.QUEUED,
    Status.REQUIRES_REVIEW,
    Status.FAILED,
    Status.REJECTED,
}
MISSES_BEFORE_CLOSED = 2


@dataclass
class MergeStats:
    new: int = 0
    updated: int = 0
    duplicates: int = 0
    closed: int = 0
    skipped: int = 0
    capped: bool = False  # more new listings are waiting for the next run


def _find_duplicate(
    session: Session, item: Listing, source: Source, company: str, terms: list[str]
) -> Internship | None:
    rows = session.scalars(
        select(Internship).where(
            Internship.company_key == company_key(company), Internship.title_key == title_key(item.title)
        )
    ).all()
    incoming = parse_job_url(item.apply_url or item.url)
    for row in rows:
        existing = parse_job_url(row.apply_url)
        # Two IDs on the same platform are two separate requisitions, even with equal titles.
        if incoming and existing and incoming.platform == existing.platform:
            continue
        if any(s.source_id == source.id for s in row.sightings):
            continue
        if row.terms and terms and not set(row.terms) & set(terms):
            continue
        if row.posted_at and item.posted_at and abs(row.posted_at - item.posted_at) > timedelta(days=90):
            continue
        if locations_overlap(row.locations, item.locations):
            return row
    return None


def _refresh(row: Internship, item: Listing) -> None:
    """Fill gaps from a richer source without overwriting data that is already present."""
    row.last_seen_at = utcnow()
    if len(item.description) > len(row.description):
        row.description = item.description
        row.untrusted_flags = scan_injection(f"{item.title}\n{item.description}")
    row.compensation = row.compensation or item.compensation or extract_compensation(item.description)
    row.posted_at = min(filter(None, (row.posted_at, item.posted_at)), default=None)
    row.locations = list(dict.fromkeys([*row.locations, *item.locations])) if not row.locations else row.locations
    row.extra = {**item.extra, **(row.extra or {})}
    if row.status in (Status.DISCOVERED, Status.ELIGIBLE) and not parse_job_url(row.apply_url):
        better = item.apply_url or item.url
        if parse_job_url(better):
            row.apply_url, row.platform = better, parse_job_url(better).platform  # type: ignore[union-attr]


def merge(session: Session, source: Source, result: FetchResult, config: AppConfig) -> MergeStats:
    stats = MergeStats()
    now = utcnow()
    known = {s.external_id: s for s in session.scalars(select(Sighting).where(Sighting.source_id == source.id))}
    seen: set[str] = set()
    oldest = now - timedelta(days=config.matching.max_age_days)

    for item in sorted(result.listings, key=lambda x: x.posted_at or now, reverse=True):
        if item.external_id in seen:
            continue
        sighting = known.get(item.external_id)
        if sighting:
            seen.add(item.external_id)
            sighting.last_seen_at, sighting.missing_count = now, 0
            row = sighting.internship
            _refresh(row, item)
            if row.status == Status.CLOSED and not (row.application and row.application.submit_started_at):
                transition(session, row, Status.DISCOVERED, "listing reopened")
            stats.updated += 1
            continue
        if not (item.is_intern or is_internship(item.title, config.discovery.title_keywords)):
            stats.skipped += 1
            continue
        if item.posted_at and item.posted_at < oldest:
            stats.skipped += 1
            continue
        if stats.new >= config.discovery.max_new_per_run:
            stats.skipped, stats.capped = stats.skipped + 1, True
            continue
        seen.add(item.external_id)
        company = (item.company or source.company or source.token).strip()
        apply_url = item.apply_url or item.url
        terms = item.terms or extract_terms(item.title) or extract_terms(item.description[:3000])
        key = canonical_key(apply_url)
        match = session.scalar(select(Internship).where(Internship.canonical_key == key))
        match = match or _find_duplicate(session, item, source, company, terms)
        if match:
            row = match
            _refresh(row, item)
            stats.duplicates += 1
        else:
            ref = parse_job_url(apply_url)
            row = Internship(
                company=company[:300],
                company_key=company_key(company)[:300],
                title=item.title[:500],
                title_key=title_key(item.title)[:500],
                locations=item.locations,
                remote=item.remote,
                description=item.description,
                compensation=item.compensation or extract_compensation(item.description),
                url=item.url,
                apply_url=apply_url,
                canonical_key=key,
                platform=ref.platform if ref else "generic",
                terms=terms,
                extra=item.extra,
                posted_at=item.posted_at,
                status=Status.DISCOVERED,
                untrusted_flags=scan_injection(f"{item.title}\n{item.description}"),
            )
            session.add(row)
            session.flush()
            stats.new += 1
        row.sightings.append(
            Sighting(source_id=source.id, external_id=item.external_id[:300], url=item.url, last_seen_at=now)
        )
        session.flush()

    if result.complete:
        for ext, sighting in known.items():
            if ext in seen:
                continue
            sighting.missing_count += 1
            row = sighting.internship
            if (
                sighting.missing_count >= MISSES_BEFORE_CLOSED
                and row.status in CLOSABLE
                and all(s.missing_count >= MISSES_BEFORE_CLOSED for s in row.sightings)
            ):
                transition(session, row, Status.CLOSED, "no longer listed")
                stats.closed += 1
    return stats


async def run_source(source_id: int, client: PoliteClient) -> MergeStats:
    with session_scope() as s:
        source = s.get(Source, source_id)
        if source is None:
            return MergeStats()
        platform, token, company = source.platform, source.token, source.company
        rpm = load_config(s).platform(platform).requests_per_minute
        source.last_run_at = utcnow()
    try:
        result = await ADAPTERS[platform].fetch(token, client, rpm, company)
    except Exception as exc:
        with session_scope() as s:
            if source := s.get(Source, source_id):
                # A site that is down for a while must not be dropped like one that is gone.
                down = isinstance(exc, FetchError) and exc.retryable
                source.failures = min(source.failures + 1, 2) if down and source.found else source.failures + 1
                source.last_error = f"{type(exc).__name__}: {exc}"[:500]
                if source.found and not source.watchlisted:
                    # Old links often lead to boards that no longer exist. Drop those without bothering the applicant.
                    source.enabled = source.failures < 3 and not isinstance(exc, NotFound | RobotsDisallowed)
                else:
                    record(s, "discovery", f"{platform}/{token} failed: {exc}", level="warning")
        raise
    with session_scope() as s:
        source = s.get(Source, source_id)
        if source is None:
            return MergeStats()
        stats = MergeStats() if result.unchanged else merge(s, source, result, load_config(s))
        if stats.capped:
            client.etags.clear()  # an unchanged list would otherwise hide the rest
        source.last_success_at, source.last_error, source.failures = utcnow(), None, 0
        if not result.unchanged:
            source.last_count = len(result.listings)
        if stats.new or stats.closed:
            record(
                s,
                "discovery",
                f"{company or token}: {stats.new} new, {stats.duplicates} duplicate, {stats.closed} closed",
                data={"source": f"{platform}/{token}", **stats.__dict__},
            )
        return stats


async def enrich(internship_id: int, client: PoliteClient) -> bool:
    """Fetch the full posting. Returns False when it turned out to be closed."""
    with session_scope() as s:
        row = s.get_one(Internship, internship_id)
        ref, url = parse_job_url(row.apply_url), row.apply_url
        rpm = load_config(s).platform(row.platform).requests_per_minute
    try:
        if ref:
            item = await ADAPTERS[ref.platform].detail(ref, client, rpm)
        else:
            page = ADAPTERS["career_page"]
            assert isinstance(page, CareerPage)
            item = await page.page(url, client, rpm)
    except NotFound:
        with session_scope() as s:
            row = s.get_one(Internship, internship_id)
            if row.status in CLOSABLE:
                transition(s, row, Status.CLOSED, "the posting no longer exists")
        return False
    if item:
        with session_scope() as s:
            row = s.get_one(Internship, internship_id)
            _refresh(row, item)
            row.terms = row.terms or extract_terms(item.description[:3000])
    return True
