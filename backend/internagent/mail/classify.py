"""Rules that recognise recruiting emails and match them to an application."""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime

from internagent.db.models import Internship, Status
from internagent.discovery.normalize import company_key
from internagent.profile.facts import tokens


@dataclass
class Mail:
    id: str
    sender: str
    subject: str
    snippet: str
    received_at: datetime | None


_RULES: list[tuple[str, re.Pattern[str]]] = [
    (
        "rejection",
        re.compile(
            r"not (?:be )?(?:moving|move) forward|(?:with|pursue|selected) other (?:candidates|applicants)|decided not to|"
            r"(?:not|n't) (?:been |be )?selected|(?:position|role) has been filled|(?:not|n't) be proceeding|regret to inform|"
            r"unfortunately,? (?:we )?(?:are|were|will|have|you|your)\b.{0,60}\b(?:not|unable to (?:offer|move|proceed|progress))\b",
            re.I,
        ),
    ),
    (
        "offer",
        re.compile(
            r"(?:pleased|excited|happy|delighted) to (?:extend|offer) (?:you|an offer)|offer letter|internship offer|offer of (?:employment|internship)",
            re.I,
        ),
    ),
    (
        "assessment",
        re.compile(
            r"hackerrank|codesignal|codility|coderbyte|(?:online|technical|coding|skills) (?:assessment|challenge|test)|take-?home",
            re.I,
        ),
    ),
    (
        "interview",
        re.compile(
            r"(?:schedule|invit\w+|set up|availability|book)\b.{0,60}\b(?:interview|phone screen|call|chat|conversation)|interview (?:invitation|confirmation|request)|next round",
            re.I,
        ),
    ),
    (
        "confirmation",
        re.compile(
            r"(?:thank(?:s| you) for (?:applying|your (?:application|interest))|application (?:was |has been |is )?(?:received|submitted|confirmation)|"
            r"(?:we(?:'ve| have)?|we) received your application)",
            re.I,
        ),
    ),
]
_CONDITIONAL = re.compile(
    r"^\W*(?:if|should|once|when|in the event)\b|\bif (?:there is|there's|we|your|you are|you're|selected|it)\b|\b(?:may|might) (?:be|reach|contact|invite)|"
    r"(?:unable|not able|cannot|can't) (?:to )?(?:respond|reply|contact|provide)",
    re.I,
)
NEXT_STATUS = {
    "rejection": Status.EMPLOYER_REJECTED,
    "offer": Status.OFFER,
    "assessment": Status.ASSESSMENT,
    "interview": Status.INTERVIEW,
    "confirmation": Status.SUBMITTED,
}


def classify_mail(mail: Mail) -> str | None:
    text = f"{mail.subject}\n{mail.snippet}".replace("’", "'")
    # "If there is a match we will schedule an interview" announces nothing.
    sentences = re.split(r"(?<=[.!?])\s+|\n+", text)
    certain = "\n".join(x for x in sentences if not _CONDITIONAL.search(x))
    return next((name for name, pattern in _RULES if pattern.search(certain)), None)


def match_application(mail: Mail, applied: list[Internship]) -> Internship | None:
    """The company must be named. With several applications there, the title must single one out."""
    text = f" {company_key(f'{mail.sender} {mail.subject} {mail.snippet}'.replace('@', ' ').replace('.', ' '))} "
    hits = [
        j
        for j in applied
        if f" {j.company_key} " in text
        or (len(j.company_key) > 5 and j.company_key.replace(" ", "") in text.replace(" ", ""))
    ]
    if len(hits) <= 1:
        return hits[0] if hits else None
    words = set(tokens(f"{mail.subject} {mail.snippet}"))
    scored = sorted(
        ((len(set(tokens(j.title)) & words) / (len(set(tokens(j.title))) or 1), j.id, j) for j in hits), reverse=True
    )
    return scored[0][2] if scored[0][0] >= 0.6 and scored[0][0] > scored[1][0] else None
