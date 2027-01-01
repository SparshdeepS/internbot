"""Applicant profile: the single source of truth for every application."""

from __future__ import annotations

import re
import uuid
from datetime import date
from typing import Literal

from pydantic import BaseModel, Field, field_validator


def _id() -> str:
    return uuid.uuid4().hex[:8]


class Address(BaseModel):
    street: str = ""
    city: str = ""
    state: str = ""
    postal_code: str = ""
    country: str = ""


class Personal(BaseModel):
    first_name: str = ""
    middle_name: str = ""
    last_name: str = ""
    preferred_name: str = ""
    email: str = ""
    phone: str = ""
    address: Address = Field(default_factory=Address)

    @field_validator("email")
    @classmethod
    def _email(cls, v: str) -> str:
        v = v.strip()
        if v and not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", v):
            raise ValueError("not a valid email address")
        return v

    @property
    def full_name(self) -> str:
        return " ".join(p for p in (self.first_name, self.middle_name, self.last_name) if p)


class Links(BaseModel):
    linkedin: str = ""
    github: str = ""
    portfolio: str = ""
    other: str = ""


class Education(BaseModel):
    id: str = Field(default_factory=_id)
    school: str
    country: str = ""
    degree_level: Literal["high_school", "associate", "bachelor", "master", "phd", "other"] = "bachelor"
    degree: str = ""
    majors: list[str] = Field(default_factory=list)
    minors: list[str] = Field(default_factory=list)
    gpa: float | None = Field(None, ge=0, le=10)
    gpa_scale: float = Field(4.0, gt=0, le=10)
    start: date | None = None
    graduation: date | None = None
    coursework: list[str] = Field(default_factory=list)


class Experience(BaseModel):
    id: str = Field(default_factory=_id)
    company: str
    title: str
    location: str = ""
    start: date | None = None
    end: date | None = None  # None = current position
    bullets: list[str] = Field(default_factory=list)
    skills: list[str] = Field(default_factory=list)


class Project(BaseModel):
    id: str = Field(default_factory=_id)
    name: str
    url: str = ""
    bullets: list[str] = Field(default_factory=list)
    skills: list[str] = Field(default_factory=list)


class Skill(BaseModel):
    name: str = Field(min_length=1)
    years: float | None = Field(None, ge=0, le=60)


class Preferences(BaseModel):
    description: str = Field("", max_length=2000)  # what the applicant wants, in their own words
    role_keywords: list[str] = Field(default_factory=list)
    excluded_keywords: list[str] = Field(default_factory=list)
    excluded_companies: list[str] = Field(default_factory=list)
    locations: list[str] = Field(default_factory=list)  # empty = anywhere
    countries: list[str] = Field(default_factory=list)
    remote_ok: bool = True
    willing_to_relocate: bool | None = None
    terms: list[str] = Field(default_factory=list)  # e.g. "Summer 2027"
    available_from: date | None = None
    available_until: date | None = None
    desired_hourly_rate: str = ""
    minimum_hourly_usd: float | None = Field(None, ge=0)


class WorkAuthorization(BaseModel):
    """Facts only. They are used on forms solely when the matching policy below is approved."""

    authorized_countries: list[str] = Field(default_factory=list)
    needs_sponsorship_now: bool | None = None
    needs_sponsorship_future: bool | None = None
    citizenships: list[str] = Field(default_factory=list)
    permanent_resident_of: list[str] = Field(default_factory=list)
    has_security_clearance: bool | None = None


SensitiveCategory = Literal[
    "work_authorization",
    "sponsorship",
    "citizenship",
    "security_clearance",
    "criminal_history",
    "demographics",
    "privacy_consent",
    "attestation",
    "signature",
    "legal_declaration",
    "marketing_consent",
]
SENSITIVE_CATEGORIES: tuple[str, ...] = SensitiveCategory.__args__  # type: ignore[attr-defined]


class Policy(BaseModel):
    """How to treat a sensitive category.

    answer  - use the applicant's stated facts / value
    decline - choose "prefer not to say" (or leave blank when optional)
    review  - always stop and ask (default)
    """

    action: Literal["answer", "decline", "review"] = "review"
    value: str = ""


class Demographics(BaseModel):
    gender: str = ""
    race: str = ""
    hispanic: str = ""
    veteran: str = ""
    disability: str = ""
    pronouns: str = ""
    sexual_orientation: str = ""
    transgender: str = ""


class Declarations(BaseModel):
    """Separate facts, because one blanket "No" would also answer "Are you at least 18?"."""

    adult: bool | None = None  # 18 or older
    criminal_record: bool | None = None  # any arrest, conviction or pending charge
    background_check: bool | None = None  # agrees to one
    drug_test: bool | None = None  # agrees to one
    restrictive_agreement: bool | None = None  # bound by a non-compete, NDA or similar
    government_role: bool | None = None  # works or worked for a government, or holds public office


# Asked once during setup, because the answers are the same for every employer.
UPFRONT: dict[str, str] = {
    "work_authorization": "work authorization",
    "sponsorship": "visa sponsorship",
    "citizenship": "citizenship",
    "security_clearance": "security clearance",
    "criminal_history": "criminal history",
    "legal_declaration": "legal declarations",
    "demographics": "gender, race, veteran status and disability",
}


class ProfileData(BaseModel):
    personal: Personal = Field(default_factory=Personal)
    links: Links = Field(default_factory=Links)
    education: list[Education] = Field(default_factory=list)
    experience: list[Experience] = Field(default_factory=list)
    projects: list[Project] = Field(default_factory=list)
    skills: list[Skill] = Field(default_factory=list)
    certifications: list[str] = Field(default_factory=list)
    awards: list[str] = Field(default_factory=list)
    languages: list[str] = Field(default_factory=list)
    preferences: Preferences = Field(default_factory=Preferences)
    work_authorization: WorkAuthorization = Field(default_factory=WorkAuthorization)
    demographics: Demographics = Field(default_factory=Demographics)
    declarations: Declarations = Field(default_factory=Declarations)
    policies: dict[SensitiveCategory, Policy] = Field(default_factory=dict)
    referral_source: str = ""  # answer to "How did you hear about us?"

    def policy(self, category: str) -> Policy:
        return self.policies.get(category) or Policy()  # type: ignore[call-overload]

    @property
    def current_education(self) -> Education | None:
        return max(self.education, key=lambda e: e.graduation or date.min, default=None)

    def undecided(self) -> list[str]:
        """Sensitive topics without a rule, or set to "answer" without the facts to do so."""
        w, c, d = self.work_authorization, self.declarations, self.demographics
        facts: dict[str, tuple[object, ...]] = {
            "work_authorization": (w.authorized_countries or None,),
            "sponsorship": (w.needs_sponsorship_now, w.needs_sponsorship_future),
            "citizenship": (w.citizenships or None,),
            "security_clearance": (w.has_security_clearance,),
            "criminal_history": (c.criminal_record, c.background_check, c.drug_test),
            "legal_declaration": (c.adult, c.restrictive_agreement, c.government_role),
            "demographics": tuple(v or None for v in (d.gender, d.race, d.hispanic, d.veteran, d.disability)),
        }
        return [
            label
            for key, label in UPFRONT.items()
            if key not in self.policies or (self.policy(key).action == "answer" and None in facts[key])
        ]

    def empty_details(self) -> list[dict[str, str]]:
        """Optional details that forms often ask for. Each gap can become a question later."""
        a, links, prefs, edu = self.personal.address, self.links, self.preferences, self.current_education
        checks: tuple[tuple[str, str, object], ...] = (
            ("basics", "full address", all((a.street, a.city, a.state, a.postal_code, a.country))),
            ("basics", "LinkedIn", links.linkedin),
            ("basics", "GitHub", links.github),
            ("basics", "portfolio", links.portfolio),
            ("education", "degree name", edu and edu.degree),
            ("education", "major", edu and edu.majors),
            ("education", "GPA", edu and edu.gpa is not None),
            ("experience", "experience", self.experience),
            ("experience", "projects", self.projects),
            ("skills", "skills", self.skills),
            (
                "skills",
                "years of use for your skills",
                not self.skills or any(s.years is not None for s in self.skills),
            ),
            ("preferences", "internships you want", prefs.role_keywords or prefs.description.strip()),
            ("preferences", "terms", prefs.terms),
            ("preferences", "available dates", prefs.available_from and prefs.available_until),
            ("preferences", "relocation", prefs.willing_to_relocate is not None),
            ("preferences", "desired pay", prefs.desired_hourly_rate),
            ("preferences", "how you hear about jobs", self.referral_source),
        )
        return [{"tab": tab, "label": label} for tab, label, value in checks if not value]

    def missing_essentials(self) -> list[str]:
        """Fields without which no application can be prepared."""
        p, missing = self.personal, []
        for label, value in (
            ("first name", p.first_name),
            ("last name", p.last_name),
            ("email", p.email),
            ("phone", p.phone),
            ("education", self.education),
        ):
            if not value:
                missing.append(label)
        edu = self.current_education
        if edu and not edu.graduation:
            missing.append("graduation date")
        return missing
