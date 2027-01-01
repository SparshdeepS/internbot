"""Applies the applicant's legal and personal facts, and only where a question asks exactly for that fact."""

from __future__ import annotations

import re

from internagent.answers.fields import CHOICE_KINDS, FormField, decline_option
from internagent.profile.schema import Declarations

# Wording that reverses, limits or extends a question. A person answers those.
_TRICKY = re.compile(
    r"\b(?:not|never|no|without|free (?:of|from)|except|unless|other than|if|which|what|when|describe|explain|list|details?)\b|n't\b"
)
_CONSENT = re.compile(r"\b(?:willing|consent|agree|authori[sz]e|submit to|undergo|complete|take)\b")
_RESTRICTED = re.compile(
    r"non-?\s?(?:compete|solicit|disclosure)|restrictive covenant|"
    r"\b(?:agreements?|contracts?|contractual|obligations?|restrictions?)\b.{0,90}\b(?:restrict|prevent|prohibit|limit|interfere|conflict)"
)


def _asked(question: str) -> str:
    """Only the question itself: forms often add "A conviction will not disqualify you"."""
    text = question.lower().replace("’", "'")
    return " ".join(re.findall(r"[^.?!]*\?", text)).strip() or text


def _only_no(value: bool | None) -> bool | None:
    """A "yes" here always needs context (what, when, to whom), so the applicant answers it each time."""
    return False if value is False else None


def declared(f: FormField, category: str, facts: Declarations) -> bool | None:
    q = _asked(f.question)
    if f.kind not in CHOICE_KINDS | {"checkbox", "text"} or _TRICKY.search(q):
        return None
    if category == "criminal_history":
        background = re.search(r"background (?:check|screen|investigation)", q)
        drugs = re.search(r"drug (?:test|screen)", q)
        record = re.search(r"convict|felon|misdemeanou?r|\barrest|pending charges|criminal (?:record|history|offen)", q)
        if background or drugs:
            if record or re.search(r"\bpass\b", q) or not _CONSENT.search(q):
                return None
            agreed = {v for hit, v in ((background, facts.background_check), (drugs, facts.drug_test)) if hit}
            return agreed.pop() if len(agreed) == 1 else None
        return _only_no(facts.criminal_record) if record else None
    topics = [
        bool(re.search(r"\b1[6-8]\b", q)),
        bool(_RESTRICTED.search(q)),
        bool(re.search(r"government (?:official|employee)|public official", q)),
    ]
    if sum(topics) != 1:
        return None
    if topics[0]:
        under = re.search(r"\b(?:under|below|younger than)\b", q)
        over = re.search(r"\b(?:at least|over|older|above|minimum)\b", q)
        if facts.adult is None or bool(under) == bool(over):
            return None
        if facts.adult is False and not re.search(r"\b18\b", q):
            return None  # under 18 says nothing about 16 or 17
        return facts.adult if over else not facts.adult
    if topics[1]:
        asks_to_sign = re.search(r"\b(?:willing|sign|agree to|consent|acknowledge|accept)\b", q)
        return None if asks_to_sign else _only_no(facts.restrictive_agreement)
    return None if re.search(r"relative|family|related|spouse", q) else _only_no(facts.government_role)


def status_option(value: str, options: list[str]) -> str | None:
    """Match a yes or no to statements such as "I am not a protected veteran"."""
    answer = value.strip().lower()
    if answer not in ("yes", "no") or any(re.match(r"(?:yes|no)\b", o.strip(), re.I) for o in options):
        return None  # plain yes/no lists are matched the usual way
    declined = decline_option(options)
    stated = [o for o in options if o != declined]
    negative = [o for o in stated if re.search(r"\bnot\b|n['’]t\b", o, re.I)]
    positive = [o for o in stated if o not in negative]
    if len(negative) != 1 or len(positive) != 1:
        return None
    if answer == "no":
        return negative[0]
    return None if "protected" in positive[0].lower() else positive[0]  # not every veteran is a protected one
