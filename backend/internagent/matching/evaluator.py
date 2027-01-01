"""Stage two: the model reads requirements and judges each one; code computes the score.

Small models are unreliable at producing a calibrated 0-100 number but decent at reading. So the model
only labels requirements, every label needs a quote that exists in the posting and a fact that exists in
the profile, and the arithmetic below is deterministic and explainable.
"""

from __future__ import annotations

import re
from typing import Any, Literal

from pydantic import BaseModel, Field

from internagent.ai.service import AIService
from internagent.config import AppConfig
from internagent.db.models import Internship, Status
from internagent.matching.rules import RuleResult, split_requirements, title_matches
from internagent.profile.facts import all_skill_names, profile_facts, retrieve
from internagent.profile.schema import ProfileData
from internagent.security.untrusted import UNTRUSTED_NOTICE, wrap

Grade = Literal["strong", "good", "partial", "weak"]
GRADES: dict[str, float] = {"strong": 1.0, "good": 0.8, "partial": 0.5, "weak": 0.15}


class Requirement(BaseModel):
    quote: str = Field(max_length=160, description="Exact words copied from the posting")
    mandatory: bool
    fact_ids: list[str] = Field(max_length=4, description="IDs of applicant facts about this; empty if none")
    status: Literal["met", "not_met", "unclear"]


class Evaluation(BaseModel):
    requirements: list[Requirement] = Field(max_length=10)
    skill_alignment: Grade = Field(description="How well the applicant's skills fit the daily work")
    role_fit: Grade = Field(description="How well the role fits what the applicant wants")
    confidence: float = Field(ge=0, le=1)


SYSTEM = f"""You compare an internship posting with an applicant's verified facts.
List up to 8 concrete applicant requirements from the posting. Skip duties, benefits, dates and legal boilerplate.
For each: copy an exact short quote, say whether it is mandatory (items under preferred, bonus or nice-to-have are not),
cite the IDs of facts that bear on it, then judge it.
"met": a cited fact proves it. For "A or B" requirements, having either one is enough.
"not_met": a mandatory skill or condition that the facts clearly lack or contradict. Otherwise "unclear".
Grades: strong = does this kind of work already; good = most skills present; partial = some overlap; weak = little overlap.
role_fit: compare the kind of work with what the applicant wants. strong = exactly that; weak = other work, or work they
say they do not want. If they only name fields, any role in those fields is good or strong.
Judge only from the facts given.
{UNTRUSTED_NOTICE}"""

# Topics that code decides better than a small model. Matched against the quoted requirement.
_TOPICS = (
    ("graduation", re.compile(r"graduat(?:e|ing|ion)\b(?! (?:student|degree|program))", re.I)),
    ("gpa", re.compile(r"\bg\.?p\.?a\b", re.I)),
    ("sponsorship", re.compile(r"sponsor|visa", re.I)),
    ("citizenship", re.compile(r"citizen", re.I)),
    ("degree", re.compile(r"\b(pursuing|enrolled|degree|bachelor|master|ph\.?d)", re.I)),
)


_ASKS_SKILL = re.compile(r"\b(experience|proficien\w*|knowledge|familiar\w*|fluen\w*|skills?|expertise)\b", re.I)


def _norm(text: str) -> str:
    return " ".join(re.sub(r"[^a-z0-9+#.]+", " ", text.lower()).split()).strip(" .")


def skill_hits(profile: ProfileData, text: str) -> list[str]:
    return [s for s in all_skill_names(profile) if re.search(rf"(?<![\w+#]){re.escape(s)}(?![\w+#])", text, re.I)]


def _ratio(items: list[Requirement], empty: float) -> float:
    weights = {"met": 1.0, "unclear": 0.6, "not_met": 0.0}
    return sum(weights[i.status] for i in items) / len(items) if items else empty


def _quoted(items: list[Requirement], limit: int = 2) -> str:
    shown = "; ".join(f"“{i.quote.strip(' .')}”" for i in items[:limit])
    return shown + (f" and {len(items) - limit} more" if len(items) > limit else "")


def explain(mandatory: list[Requirement], preferred: list[Requirement], hits: list[str], ev: Evaluation) -> str:
    """Written by code from the checked judgements, so it can never contradict them."""
    out = []
    if mandatory:
        met = sum(r.status == "met" for r in mandatory)
        out.append(f"You meet {met} of {len(mandatory)} mandatory requirements.")
        if missing := [r for r in mandatory if r.status == "not_met"]:
            out.append(f"Not met: {_quoted(missing)}.")
        if unclear := [r for r in mandatory if r.status == "unclear"]:
            out.append(f"Your profile does not settle {_quoted(unclear)}.")
    if preferred:
        out.append(
            f"You have {sum(r.status == 'met' for r in preferred)} of {len(preferred)} preferred qualifications."
        )
    if hits:
        out.append(f"Your skills it mentions: {', '.join(hits[:6])}.")
    out.append(f"Skill fit looks {ev.skill_alignment} and role fit {ev.role_fit}.")
    return " ".join(out)


def score(
    evaluation: Evaluation, job: Internship, profile: ProfileData, rules: RuleResult, config: AppConfig
) -> dict[str, Any]:
    _, preferred_text = split_requirements(job.description)
    posting, preferred_norm = _norm(f"{job.title} {job.description}"), _norm(preferred_text)
    fact_ids = {f.id for f in profile_facts(profile)}
    kept: list[Requirement] = []
    for req in evaluation.requirements:
        quote = _norm(req.quote)
        if len(quote) < 4 or quote not in posting:
            continue  # invented requirement
        req = req.model_copy(update={"fact_ids": [f for f in req.fact_ids if f in fact_ids]})
        if quote in preferred_norm:
            req.mandatory = False
        if req.status == "met" and not req.fact_ids:
            req.status = "unclear"
        # Deterministic checks outrank the model on the same topic.
        topic = next((name for name, pattern in _TOPICS if pattern.search(req.quote)), None)
        rule = next((c for c in rules.checks if c["name"] == topic and c["status"] != "unknown"), None)
        if rule:
            req.status = rule["status"]
        elif req.mandatory and req.status == "unclear" and not req.fact_ids and _ASKS_SKILL.search(req.quote):
            req.status = "not_met"  # a required skill with no supporting fact goes to a person
        kept.append(req)

    mandatory, preferred = [r for r in kept if r.mandatory], [r for r in kept if not r.mandatory]
    hits = skill_hits(profile, f"{job.title}\n{job.description}")
    skills = 0.5 * GRADES[evaluation.skill_alignment] + 0.5 * min(1.0, len(hits) / 5)
    known = [c for c in rules.checks if c["name"] in ("role", "location", "term", "country")]
    fit = sum({"met": 1.0, "unknown": 0.5, "not_met": 0.0}[c["status"]] for c in known) / len(known) if known else 0.7
    parts = {
        "mandatory requirements": (40, _ratio(mandatory, 0.7)),
        "preferred qualifications": (10, _ratio(preferred, 0.7)),
        "skills": (25, skills),
        "role fit": (15, GRADES[evaluation.role_fit]),
        "your preferences": (10, fit),
    }
    total = sum(w * v for w, v in parts.values())
    caps = []
    unmet = [r for r in mandatory if r.status == "not_met"]
    if unmet and len(unmet) * 2 > len(mandatory):
        total = min(total, config.matching.review_threshold - 1)
        caps.append("most mandatory requirements are not met")
    elif unmet:
        total = min(total, config.matching.auto_apply_threshold - 1)
        caps.append("a mandatory requirement looks unmet")
    if evaluation.confidence < config.matching.min_ai_confidence:
        total = min(total, config.matching.auto_apply_threshold - 1)
        caps.append("the model was not confident")
    if not kept:
        total = min(total, config.matching.auto_apply_threshold - 1)
        caps.append("no verifiable requirements were found in the posting")
    if profile.preferences.description.strip() and evaluation.role_fit in ("weak", "partial"):
        weak = evaluation.role_fit == "weak"
        limit = config.matching.review_threshold if weak else config.matching.auto_apply_threshold
        total = min(total, limit - 1)
        caps.insert(0, "not the kind of internship you described" if weak else "only partly what you described")
    if not title_matches(job.title, profile):
        # Small models are generous: a merchandising role once scored 91 for a software student.
        total = min(total, config.matching.auto_apply_threshold - 1)
        caps.append("the title names none of the roles you want")
    return {
        "score": round(max(0.0, total), 1),
        "parts": {k: {"weight": w, "value": round(v, 2)} for k, (w, v) in parts.items()},
        "requirements": [r.model_dump() for r in kept],
        "skill_hits": hits,
        "caps": caps,
        "summary": explain(mandatory, preferred, hits, evaluation),
        "confidence": evaluation.confidence,
        "rules": rules.checks,
    }


async def evaluate(
    ai: AIService, job: Internship, profile: ProfileData, rules: RuleResult, config: AppConfig
) -> dict[str, Any]:
    facts = retrieve(profile_facts(profile), f"{job.title} {job.description}", 18)
    listed = "\n".join(f"[{f.id}] {f.text}" for f in facts)
    prefs = profile.preferences
    interests = ", ".join(prefs.role_keywords) or "not stated"
    if wish := prefs.description.strip():
        interests = f"{wish}\n(Words in titles: {interests})"
    user = f"Applicant facts:\n{listed}\n\nWhat the applicant wants: {interests}\n\nPosting:\n" + wrap(
        "posting", f"{job.title} at {job.company}\nLocation: {'; '.join(job.locations)}\n\n{job.description}", 9000
    )
    result = await ai.run(
        "evaluate",
        SYSTEM,
        user,
        Evaluation,
        accept=lambda e: e.confidence >= config.matching.min_ai_confidence,
        cache_key=f"{job.title}|{job.description}|{listed}|{interests}",
        max_tokens=2200,
    )
    return score(result.value, job, profile, rules, config) | {"model": result.model}


def decide(evaluation: dict[str, Any], job: Internship, config: AppConfig) -> tuple[Status, str]:
    value = evaluation["score"]
    if value < config.matching.review_threshold:
        why = evaluation["caps"][0] if evaluation.get("caps") else f"below {config.matching.review_threshold}"
        return Status.REJECTED, f"score {value:g}: {why}"
    if job.untrusted_flags:
        return Status.REQUIRES_REVIEW, "the posting contains text that tries to instruct AI tools"
    if value < config.matching.auto_apply_threshold:
        why = evaluation["caps"][0] if evaluation.get("caps") else f"below {config.matching.auto_apply_threshold}"
        return Status.REQUIRES_REVIEW, f"score {value:g}: {why}"
    return Status.ELIGIBLE, f"score {value:g}"
