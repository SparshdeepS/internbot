"""Answer hierarchy: approved answers, profile, retrieval-grounded model, fallback model, human."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date
from typing import Any

from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from internagent.ai.service import AIInvalid, AIService, AIUnavailable
from internagent.answers.classify import classify, is_open_ended, sensitive_categories
from internagent.answers.declarations import declared, status_option
from internagent.answers.fields import (
    CHOICE_KINDS,
    Answer,
    FormField,
    Unresolved,
    decline_option,
    declines,
    match_option,
)
from internagent.answers.grounding import ungrounded, writing_problems
from internagent.db.models import ApprovedAnswer, utcnow
from internagent.discovery.normalize import company_key
from internagent.matching.rules import country_code
from internagent.profile.facts import profile_facts, retrieve
from internagent.profile.schema import Education, Experience, ProfileData, Project
from internagent.security.untrusted import UNTRUSTED_NOTICE, scan_injection, wrap

COMPANY_SLOT = "{company}"


def question_key(question: str, company: str = "") -> str:
    """Normalised wording with the employer's name replaced, so one approval covers every employer."""
    text = question.lower().replace("’", "'")
    names = {company.lower().strip(), company_key(company)} if company else set()
    for name in sorted(filter(lambda n: len(n) > 1, names), key=len, reverse=True):
        text = re.sub(rf"(?<!\w){re.escape(name)}(?:'s)?(?!\w)", COMPANY_SLOT, text)
    text = re.sub(r"\((?:optional|required)\)|[*✱]", " ", text)
    return " ".join(re.sub(r"[^a-z0-9{}+#$%]+", " ", text).split())[:512]


@dataclass
class Context:
    company: str
    title: str = ""
    description: str = ""
    locations: list[str] = field(default_factory=list)
    min_confidence: float = 0.6


class GeneratedAnswer(BaseModel):
    sensitive: bool = Field(
        description="true if the question concerns legal status, health, demographics, criminal history or consent"
    )
    fact_ids: list[str] = Field(max_length=6, description="IDs of the facts that answer the question")
    can_answer: bool = Field(description="false when the facts do not contain what is asked")
    answer: str = Field(max_length=900, description="The final answer text only. Empty when can_answer is false")
    confidence: float = Field(ge=0, le=1)


SYSTEM = f"""You answer one question on an internship application on behalf of the applicant.
Use only the applicant facts listed. If they do not contain what is asked, set can_answer to false and leave the answer
empty; do not guess and do not explain. Never infer where the applicant lives, dates, years of experience or status
from other facts.
When options are listed, answer with one option copied exactly.
For written answers use first person, plain and specific language, real details from the facts, and no cliches or flattery.
Mention a technology, number, employer or achievement as the applicant's only if it is in the facts.
{UNTRUSTED_NOTICE}"""

_MOTIVATION = re.compile(
    r"\bwhy\b|interest(?:s|ed)? (?:you|in)|excit|motivat|good fit|drawn to|hope to (?:learn|gain)", re.I
)


def load_approved(session: Session, company: str) -> dict[str, tuple[int, str, Any]]:
    """question_key -> (id, question, answer). Company-specific answers override general ones."""
    ckey = company_key(company)
    rows = session.scalars(select(ApprovedAnswer).where(ApprovedAnswer.company_key.in_(["", ckey]))).all()
    return {r.question_key: (r.id, r.question, r.answer) for r in sorted(rows, key=lambda r: r.company_key != "")}


def save_approved(
    session: Session, question: str, answer: Any, company: str = "", *, company_only: bool = False
) -> ApprovedAnswer:
    key, ckey = question_key(question, company), company_key(company) if company_only else ""
    row = session.scalar(
        select(ApprovedAnswer).where(ApprovedAnswer.question_key == key, ApprovedAnswer.company_key == ckey)
    )
    if row:
        row.answer, row.updated_at = answer, utcnow()
    else:
        row = ApprovedAnswer(question=question, question_key=key, company_key=ckey, answer=answer)
        session.add(row)
    session.flush()
    return row


_GUARD = re.compile(
    r"\b(not|no|never|without|except|unless|now|future|current(?:ly)?|previous(?:ly)?|first|last|start|end|min(?:imum)?|max(?:imum)?|\d+)\b"
)


_FILLER = set(
    "a an the to for of in on at our your you us we please is are do does did will would this that with and or "
    "currently kindly select indicate provide enter list below following position role internship".split()
)


def near_match(key: str, approved: dict[str, tuple[int, str, Any]]) -> tuple[int, str, Any] | None:
    """Accept a reworded question only when the difference is filler. "Python" vs "PyTorch" never matches."""
    words = key.split()
    if len(words) < 4:
        return None
    for other, row in approved.items():
        theirs = other.split()
        if sorted(_GUARD.findall(other)) != sorted(_GUARD.findall(key)):
            continue
        if [w for w in words if w not in _FILLER] == [w for w in theirs if w not in _FILLER]:
            return row
    return None


def fit(f: FormField, value: Any) -> Any | None:
    """Convert a stored value to something this field accepts, or None if it cannot hold it."""
    if f.kind == "checkbox":
        if isinstance(value, bool):
            return value
        return {"yes": True, "true": True, "no": False, "false": False}.get(str(value).strip().lower())
    if f.kind == "checkbox_group":
        values = value if isinstance(value, list) else [value]
        hits = [match_option(str(v), f.options) for v in values]
        return hits if hits and all(hits) else None
    text = (
        ", ".join(map(str, value))
        if isinstance(value, list)
        else "Yes"
        if value is True
        else "No"
        if value is False
        else str(value)
    )
    if f.kind in CHOICE_KINDS:
        # Search-as-you-type comboboxes reveal their options only after typing.
        if not f.options:
            return text if f.kind == "combobox" and text else None
        return match_option(text, f.options)
    if f.max_length and len(text) > f.max_length:
        return None
    if f.kind == "number":
        m = re.search(r"\d+(?:\.\d+)?", text.replace(",", ""))
        return m[0] if m else None
    return text or None


def _first_fit(f: FormField, *values: Any) -> Any | None:
    for v in values:
        if v not in (None, "") and (got := fit(f, v)) is not None:
            return got
    return None


# Questions such as "Are you pursuing a degree in a technical field?" need reading, not only a lookup.
_JUDGED = {"degree", "degree_level", "discipline", "enrolled"}


class Resolver:
    def __init__(
        self, profile: ProfileData, approved: dict[str, tuple[int, str, Any]], ctx: Context, ai: AIService | None
    ):
        self.profile, self.approved, self.ctx, self.ai = profile, approved, ctx, ai
        self.used_approved: set[int] = set()

    async def resolve(self, f: FormField) -> Answer | Unresolved:
        q = f.question
        if not q and not f.name:
            return Unresolved("this field has no readable label") if f.required else Answer(None, "blank")
        if scan_injection(" ".join([q, f.help, *f.options])):
            return Unresolved("this question contains text that tries to instruct AI tools", "unknown")

        # A general "No, never worked for {company}" must not override a job that is in the profile.
        if classify(q) == "previously_employed" and self._worked_here():
            got = fit(f, True)
            return (
                Answer(got, "profile", "employment history")
                if got is not None
                else Unresolved("you worked here before; choose the right option", "option")
            )

        # 1. Previously approved answers
        key = question_key(q, self.ctx.company)
        row = self.approved.get(key)
        sensitive = sensitive_categories(f"{q} {f.help if f.kind == 'checkbox' else ''}")
        if f.kind == "checkbox_group" and not sensitive:
            sensitive = sensitive_categories(" ".join(f.options)) if len(f.options) == 1 else []
        if row is None and not sensitive:
            row = near_match(key, self.approved)
        if row:
            value = fit(f, row[2])
            if value is not None:
                self.used_approved.add(row[0])
                return Answer(value, "approved", "an answer you approved earlier")
            return Unresolved("your approved answer does not match the options offered here", "option", row[2])

        # Sensitive questions are decided by policy alone and never reach a model.
        if sensitive:
            return self._sensitive(f, sensitive)

        # 2. Deterministic profile lookup
        open_ended = is_open_ended(q, f.kind) and not self._entry(f)
        if not open_ended:
            intent = classify(q) or classify(f.name.replace("_", " "))
            got = self._profile(f, intent)
            if got is not None:
                return got
            # A fact about the applicant is either in the profile or only they know it. A model would infer one,
            # for example a home city from the name of a university.
            if f.required and intent and not (intent in _JUDGED and self.profile.current_education):
                return Unresolved("your profile does not have this", "unknown")
        if not f.required and not open_ended:
            return Answer(None, "blank", "optional, and not covered by your profile")
        if f.kind == "file":
            return Unresolved(f"this application wants an extra file: {q}") if f.required else Answer(None, "blank")

        # 3-5. Retrieval, model, fallback
        return await self._generate(f)

    # -- sensitive ---------------------------------------------------------------------------------

    def _blank_or(self, f: FormField, reason: str, category: str) -> Answer | Unresolved:
        return Unresolved(reason, category)

    def _sensitive(self, f: FormField, categories: list[str]) -> Answer | Unresolved:
        # "Authorized to work without sponsorship?" needs both facts. Otherwise the first category decides,
        # but every matched category must be permitted by policy.
        label = categories[0]
        strong = [c for c in categories if c not in ("attestation", "legal_declaration") or c == label]
        for c in strong:
            if self.profile.policy(c).action == "review":
                if not f.required and c in ("demographics", "marketing_consent"):
                    return Answer(None, "blank", f"optional {c.replace('_', ' ')} question left blank")
                return Unresolved(f"you have not set a policy for {c.replace('_', ' ')} questions", c)
        if any(self.profile.policy(c).action == "decline" for c in strong):
            if f.kind == "checkbox" and not f.required:
                return Answer(None, "policy", "declined by policy")
            option = decline_option(f.options)
            if option:
                return Answer([option] if f.kind == "checkbox_group" else option, "policy", "declined by policy")
            if label == "marketing_consent" and (no := _first_fit(f, "No")) is not None:
                return Answer(no, "policy", "declined by policy")
            return (
                Answer(None, "policy", "declined by policy")
                if not f.required
                else Unresolved(
                    "your policy is to decline, but this question is required and has no such option", label
                )
            )
        value = self._sensitive_value(f, label, categories)
        if value is None:
            return Unresolved(f"your {label.replace('_', ' ')} details do not clearly answer this", label)
        got = fit(f, value)
        if got is None:
            return Unresolved("none of the options clearly matches your answer", label, value)
        return Answer(got, "policy", f"your {label.replace('_', ' ')} policy")

    def _sensitive_value(self, f: FormField, label: str, categories: list[str]) -> Any | None:
        q, work, policy = f.question.lower(), self.profile.work_authorization, self.profile.policy(label)
        codes = {c for c in (country_code(loc) for loc in [q, *self.ctx.locations]) if c}
        asked = country_code(q)
        place = {asked} if asked else codes
        if label != "legal_declaration" and re.search(r"\b1[6-8]\b", q) and self.profile.declarations.adult is not True:
            return None  # "Are you 18 or older and authorized to work?" asks for both
        authorized = {country_code(c) or c.upper() for c in work.authorized_countries}
        now, later = work.needs_sponsorship_now, work.needs_sponsorship_future
        if label in ("sponsorship", "work_authorization"):
            if f.kind not in CHOICE_KINDS | {"checkbox", "text"} or re.search(
                r"^(?:what|which)\b|\b(?:please )?(?:list|specify)\b|\btype of (?:visa|work)|what (?:is|visa)|your (?:current )?(?:immigration|visa|work) status",
                q,
            ):
                return policy.value or None  # asks for a visa type or status, not yes/no
            auth = None if not place or not authorized else place <= authorized
            need = None if now is None or later is None else (now or later)
            if re.search(r"\bnow\b|current", q) and not re.search(r"future|later", q) and now is not None:
                need = now
            elif re.search(r"future", q) and not re.search(r"\bnow\b|current", q) and later is not None:
                need = later
            if re.search(r"without\b.{0,60}\b(?:sponsor|visa)", q):
                return None if auth is None or need is None else auth and not need
            if (
                re.search(r"authori[sz]ed|eligible|right to work|legally", q)
                and "sponsorship" in categories
                and re.search(r"sponsor|visa", q)
            ):
                return None  # two questions in one; only a person should answer
            if label == "sponsorship":
                return None if need is None or not re.search(r"require|need|sponsor", q) else need
            return auth
        if label == "citizenship":
            countries = {country_code(c) for c in work.citizenships}
            if re.search(r"\b(what|which|list|country of)\b", q):
                return policy.value or (work.citizenships[0] if len(work.citizenships) == 1 else None)
            if re.search(r"(?:u\.?\s?s\.?a?|united states)\b.{0,12}\bcitizen", q) and countries:
                resident = "US" in {country_code(c) for c in work.permanent_resident_of}
                if "US" in countries:
                    return True
                if re.search(r"permanent resident|green card", q):
                    return resident
                return False
            return policy.value or None
        if label == "security_clearance":
            if re.search(r"\b(obtain|eligible|able to|willing)\b", q):
                return policy.value or None
            return work.has_security_clearance
        if label == "demographics":
            d = self.profile.demographics
            for pattern, value in (
                (r"hispanic|latin", d.hispanic),
                (r"veteran|military", d.veteran),
                (r"disabilit", d.disability),
                (r"transgender", d.transgender),
                (r"sexual orientation", d.sexual_orientation),
                (r"pronoun", d.pronouns),
                (r"\brace\b|ethnic", d.race),
                (r"gender|\bsex\b", d.gender),
            ):
                if re.search(pattern, q):
                    if declines(value):
                        return decline_option(f.options)
                    return status_option(value, f.options) or value or None
            return None
        if label == "signature":
            if f.kind == "date" or re.search(r"\bdate\b", q):
                return date.today().isoformat() if f.kind == "date" else f"{date.today():%m/%d/%Y}"
            return self.profile.personal.full_name or None
        if label in ("privacy_consent", "attestation"):
            # The policy covers agreeing; a question of any other shape needs its own approved answer.
            if f.kind == "checkbox" or len(f.options) == 1:
                return True if f.kind == "checkbox" else f.options[0]
            agree = [
                o
                for o in f.options
                if re.match(
                    r"(yes|i (?:agree|acknowledge|consent|certify|confirm|understand|have read)|agree|accept|acknowledg)",
                    o,
                    re.I,
                )
            ]
            return agree[0] if len(agree) == 1 else None
        if label in ("criminal_history", "legal_declaration"):
            return declared(f, label, self.profile.declarations)
        return policy.value or None  # marketing_consent: stated answer only

    def _worked_here(self) -> bool:
        here = company_key(self.ctx.company)
        return any(company_key(x.company) == here for x in self.profile.experience)

    # -- profile -----------------------------------------------------------------------------------

    def _entry(self, f: FormField) -> Education | Experience | None:
        if re.search(r"education|school", f.section, re.I):
            items: list[Any] = sorted(self.profile.education, key=lambda e: e.graduation or date.min, reverse=True)
        elif re.search(r"employ|experience|work|job", f.section, re.I):
            items = sorted(
                self.profile.experience, key=lambda e: (e.end or date.max, e.start or date.min), reverse=True
            )
        else:
            return None
        return items[f.section_index] if f.section_index < len(items) else None

    def _repeated(self, f: FormField, entry: Education | Experience) -> Answer | None:
        q = f"{f.question} {f.name}".lower()
        pairs: tuple[tuple[str, Any], ...]
        if isinstance(entry, Experience):
            pairs = (
                (r"current(?:ly)? work|present", entry.end is None),
                (r"title|position|role", entry.title),
                (r"company|employer|organi", entry.company),
                (r"location|city", entry.location),
                (r"description|responsib|summary", "\n".join(entry.bullets)),
                (r"start|from", entry.start),
                (r"\bend\b|\bto\b|until", entry.end),
            )
        else:
            level = entry.degree or entry.degree_level
            pairs = (
                (r"school|universit|college|institut", entry.school),
                (r"degree", level),
                (r"field|major|discipline", ", ".join(entry.majors)),
                (r"gpa|grade|result", entry.gpa),
                (r"start|from", entry.start),
                (r"\bend\b|\bto\b|graduat|complet", entry.graduation),
            )
        for pattern, value in pairs:
            if re.search(pattern, q):
                if isinstance(value, date):
                    got = self._date(f, value)
                elif pattern == "degree":
                    got = _first_fit(f, value, entry.degree_level if isinstance(entry, Education) else None)
                else:
                    got = fit(f, value) if value not in (None, "") else None
                return Answer(got, "profile", f"{f.section} {f.section_index + 1}") if got is not None else None
        return None

    def _date(self, f: FormField, d: date | None) -> Any | None:
        if d is None:
            return None
        q = f"{f.question} {f.name}".lower()
        if f.kind == "date":
            return d.isoformat()
        if f.kind == "month":
            return f"{d:%Y-%m}"
        if f.kind == "number":
            return f"{d:%m}" if "month" in q else str(d.day) if re.search(r"\bday\b", q) else str(d.year)
        season = "Spring" if d.month <= 5 else "Summer" if d.month <= 8 else "Fall"
        if f.kind in CHOICE_KINDS and f.options:
            forms = [f"{d:%B %Y}", f"{d:%b %Y}", f"{season} {d.year}", f"{d.year}"]
            if "year" in q or all(re.fullmatch(r"\d{4}", o.strip()) for o in f.options):
                forms = [str(d.year)]
            elif "month" in q:
                forms = [f"{d:%B}", f"{d:%b}", f"{d:%m}", str(d.month)]
            return _first_fit(f, *forms)
        if "mm/yyyy" in f"{q} {f.help.lower()}":
            return f"{d:%m/%Y}"
        if "mm/dd" in f"{q} {f.help.lower()}":
            return f"{d:%m/%d/%Y}"
        if re.search(r"\byear\b", q) and not re.search(r"month", q):
            return str(d.year)
        if re.search(r"\bmonth\b", q) and not re.search(r"year", q):
            return f"{d:%B}"
        return fit(f, f"{d:%B %Y}")

    def _profile(self, f: FormField, intent: str | None) -> Answer | Unresolved | None:
        p, prefs, links, a = (
            self.profile.personal,
            self.profile.preferences,
            self.profile.links,
            self.profile.personal.address,
        )
        edu = self.profile.current_education
        if f.section and (entry := self._entry(f)):
            if got := self._repeated(f, entry):
                return got
        if intent is None:
            return self._skill_question(f)
        q = f.question.lower()
        latest = next(
            iter(sorted(self.profile.experience, key=lambda e: (e.end or date.max, e.start or date.min), reverse=True)),
            None,
        )
        current = latest if latest and latest.end is None else None

        def give(*values: Any) -> Answer | Unresolved | None:
            got = _first_fit(f, *values)
            if got is not None:
                return Answer(got, "profile", intent.replace("_", " "))
            present = [v for v in values if v not in (None, "")]
            if present and f.required:
                return Unresolved("none of the options clearly matches your profile", "option", present[0])
            return Answer(None, "blank", "not in your profile") if not f.required else None

        simple: dict[str, tuple[Any, ...]] = {
            "first_name": (p.first_name,),
            "middle_name": (p.middle_name,),
            "last_name": (p.last_name,),
            "preferred_name": (p.preferred_name or p.first_name,),
            "full_name": (p.full_name,),
            "email": (p.email,),
            "phone": (p.phone,),
            "phone_type": ("Mobile", "Cell", "Personal Cell", "Mobile Phone"),
            "phone_country": (a.country,),
            "linkedin": (links.linkedin,),
            "github": (links.github,),
            "portfolio": (links.portfolio or (links.github if "github" in f.question.lower() else ""),),
            "other_link": (links.other,),
            "street": (a.street,),
            "city": (a.city,),
            "state": (a.state,),
            "postal_code": (a.postal_code,),
            "country": (a.country,),
            "location": (
                ", ".join(v for v in (a.city, a.state, a.country) if v),
                ", ".join(v for v in (a.city, a.state) if v),
            ),
            "compensation": (prefs.desired_hourly_rate,),
            "referral_source": (self.profile.referral_source,),
            "current_company": ((current or latest).company if latest else None,),
            "current_title": ((current or latest).title if latest else None,),
        }
        if intent in simple:
            return give(*simple[intent])
        if intent in ("street2", "phone_extension", "referrer_name"):
            return None if f.required else Answer(None, "blank")
        if intent == "previously_employed":
            return Unresolved(
                "confirm once whether you have worked for this employer; the answer is reused", "unknown", "No"
            )
        if intent == "start_date":
            return self._dated(f, prefs.available_from, intent)
        if intent == "end_date":
            return self._dated(f, prefs.available_until, intent)
        if intent == "relocation":
            return give("Yes" if prefs.willing_to_relocate else "No") if prefs.willing_to_relocate is not None else None
        if intent == "term" and prefs.terms:
            if f.kind == "checkbox_group":
                hits = [o for o in f.options for t in prefs.terms if all(w in o.lower() for w in t.lower().split())]
                return Answer(list(dict.fromkeys(hits)), "profile", "term") if hits else None
            for term in prefs.terms:
                if (
                    f.options
                    and (hit := [o for o in f.options if all(w in o.lower() for w in term.lower().split())])
                    and len(hit) == 1
                ):
                    return Answer(hit[0], "profile", "term")
            return give(*prefs.terms)
        if intent == "skill_years":
            for s in sorted(self.profile.skills, key=lambda s: -len(s.name)):
                if s.years is not None and re.search(rf"(?<!\w){re.escape(s.name.lower())}(?![\w+#])", q):
                    return give(f"{s.years:g}", f"{s.years:g} years")
            return None
        if edu:
            yes_no = f.kind in CHOICE_KINDS and {o.strip().lower() for o in f.options} == {"yes", "no"}
            place = country_code(f.question)
            if intent == "enrolled" and place and (not edu.country or country_code(edu.country) != place):
                return Unresolved("add your school's country to your profile to answer this", "unknown")
            if yes_no and intent in ("degree", "degree_level", "discipline"):
                # "Are you pursuing a degree in X or Y?" is Yes only when your major is named; otherwise a person decides.
                named = [m for m in edu.majors if re.search(rf"(?<!\w){re.escape(m.lower())}(?!\w)", q)]
                return give("Yes") if named and not re.search(r"\b(ph\.?d|master|doctor)", q) else None
            if (
                f.kind in ("text", "textarea")
                and re.search(r"\bdegree\b|\bmajor\b", q)
                and re.search(r"graduat|complet", q)
            ):
                if edu.graduation and (edu.degree or edu.majors):
                    studies = " in ".join(v for v in (edu.degree, ", ".join(edu.majors)) if v)
                    return give(f"{studies}, {edu.graduation:%B %Y}")
            if intent == "school":
                return give(edu.school)
            if intent == "gpa":
                return give(edu.gpa)
            if intent == "discipline":
                return give(", ".join(edu.majors), *edu.majors)
            if intent == "minor":
                return give(", ".join(edu.minors))
            if intent in ("degree", "degree_level"):
                return give(edu.degree, edu.degree_level.replace("_", " "))
            if intent == "graduation":
                return self._dated(f, edu.graduation, intent)
            if intent == "enrolled" and edu.graduation:
                return give(edu.graduation > date.today())
        return None

    def _dated(self, f: FormField, d: date | None, intent: str) -> Answer | Unresolved | None:
        got = self._date(f, d)
        if got is not None:
            return Answer(got, "profile", intent.replace("_", " "))
        return Unresolved("none of the options matches your date", "option", f"{d:%B %Y}") if d and f.required else None

    def _skill_question(self, f: FormField) -> Answer | None:
        """'Do you have experience with Python?' and 'Which languages do you know?'"""
        names = {s.name.lower(): s.name for s in self.profile.skills}
        used: list[Experience | Project] = [*self.profile.experience, *self.profile.projects]
        for item in used:
            names |= {s.lower(): s for s in item.skills}
        if f.kind == "checkbox_group" and re.search(
            r"language|skill|tool|technolog|framework|experience|familiar|proficien", f.question, re.I
        ):
            hits = [o for o in f.options if o.strip().lower() in names]
            return Answer(hits, "profile", "skills") if hits else None
        m = re.search(
            r"\b(?:do you have|have you|are you)\b.{0,40}\b(?:experience|proficient|familiar|knowledge|used|worked)\b.{0,15}\b(?:with|in|of|using)?\s+(.{1,40}?)\??$",
            f.question,
            re.I,
        )
        if m and f.kind in CHOICE_KINDS and m[1].strip().lower() in names:
            got = fit(f, True)
            return Answer(got, "profile", "skills") if got is not None else None
        return None

    # -- model -------------------------------------------------------------------------------------

    async def _generate(self, f: FormField) -> Answer | Unresolved:
        optional = Answer(None, "blank", "optional, and could not be answered reliably")
        if self.ai is None:
            return Unresolved("needs a written answer") if f.required else optional
        facts = retrieve(
            profile_facts(self.profile), f"{f.question} {self.ctx.title} {self.ctx.description[:2000]}", 14
        )
        if not facts:
            return Unresolved("your profile has no facts to answer this from") if f.required else optional
        ids, listed = {x.id for x in facts}, "\n".join(f"[{x.id}] {x.text}" for x in facts)
        plain = "\n".join(x.text for x in facts)
        posting = f"{self.ctx.title} at {self.ctx.company}\n{self.ctx.description[:2500]}"
        allowed = (
            f"{plain}\n{self.ctx.title} at {self.ctx.company}"  # naming the role and employer is never a false claim
        )
        choice = f.kind in CHOICE_KINDS and bool(f.options)
        limit = min(f.max_length or 900, 900)

        def check(out: GeneratedAnswer) -> None:
            if not out.can_answer or out.sensitive:
                return
            if choice and out.answer.strip() not in [o.strip() for o in f.options]:
                raise ValueError("answer must be copied exactly from the options")
            if not choice:
                if not out.answer.strip():
                    raise ValueError("answer is empty")
                if len(out.answer) > limit:
                    raise ValueError(f"answer must be at most {limit} characters")
                if bad := ungrounded(out.answer, allowed, f"{posting}\n{f.question}"):
                    raise ValueError(f"these are not in the applicant facts, remove them: {', '.join(bad[:8])}")
                if problem := writing_problems(out.answer, max_words=110):
                    raise ValueError(problem)
            if not [i for i in out.fact_ids if i in ids]:
                raise ValueError("cite at least one fact ID from the list")

        shape = (
            wrap("options", "\n".join(f.options))
            if choice
            else "Write 2 to 4 sentences, at most 80 words."
            if f.kind == "textarea"
            else "Answer in a few words, or one sentence at most."
        )
        hint = ""
        if not choice and _MOTIVATION.search(f.question):
            hint = (
                " This asks for motivation, which you can answer: name one specific thing the posting says about the work"
                " and connect it to one or two of the applicant's facts."
            )
        user = (
            f"Applicant facts:\n{listed}\n\nRole:\n{wrap('posting', posting, 3000)}\n\n"
            f"Question:\n{wrap('question', f'{f.question} {f.help}', 1500)}\n\n{shape}{hint} Maximum {limit} characters."
        )
        try:
            result = await self.ai.run(
                "answer",
                SYSTEM,
                user,
                GeneratedAnswer,
                check=check,
                max_tokens=900,
                accept=lambda o: o.can_answer and o.confidence >= self.ctx.min_confidence,
                cache_key=f"{f.question}|{f.options}|{limit}|{listed}|{posting}",
            )
        except AIInvalid:
            return (
                Unresolved("the model could not write an answer supported by your profile", "ai")
                if f.required
                else optional
            )
        except AIUnavailable:
            if f.required:
                raise
            return optional
        out = result.value
        if out.sensitive:
            return Unresolved("the model flagged this as a sensitive question", "unknown")
        if not out.can_answer:
            return Unresolved("your profile does not contain the answer", "ai") if f.required else optional
        if out.confidence < self.ctx.min_confidence:
            return Unresolved("the model was not confident in its answer", "ai", out.answer) if f.required else optional
        value = fit(f, out.answer.strip())
        if value is None:
            return Unresolved("the generated answer does not fit this field", "ai", out.answer)
        return Answer(
            value,
            "ai_fallback" if result.used_fallback else "ai",
            f"written by {result.model} from {', '.join(out.fact_ids[:4])}",
            out.confidence,
        )
