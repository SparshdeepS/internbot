"""Verified facts derived from the profile, with retrieval. Contact details are never included,
so a manipulated model has nothing private to leak into a form."""

from __future__ import annotations

import math
import re
from collections import Counter
from dataclasses import dataclass

from internagent.profile.schema import ProfileData

_WORD = re.compile(r"[a-z0-9][a-z0-9+#.]*")
_STOP = set(
    "a an and are as at be by for from has have how i in is it of on or that the this to was what when "
    "where which who why will with you your we our us do does did can could would about please describe "
    "tell any".split()
)


def tokens(text: str) -> list[str]:
    out = []
    for w in _WORD.findall(text.lower()):
        w = w.rstrip(".")
        if w and w not in _STOP:
            out.append(w[:-1] if len(w) > 4 and w.endswith("s") and not w.endswith("ss") else w)
    return out


@dataclass(frozen=True)
class Fact:
    id: str
    text: str


def profile_facts(profile: ProfileData) -> list[Fact]:
    facts: list[Fact] = []
    for e in profile.education:
        parts = [f"{e.degree or e.degree_level} at {e.school}"]
        if e.majors:
            parts.append("majoring in " + ", ".join(e.majors))
        if e.minors:
            parts.append("minor in " + ", ".join(e.minors))
        if e.graduation:
            parts.append(f"graduating {e.graduation:%B %Y}")
        if e.gpa is not None:
            parts.append(f"GPA {e.gpa}/{e.gpa_scale:g}")
        facts.append(Fact(f"edu-{e.id}", "; ".join(parts)))
        if e.coursework:
            facts.append(Fact(f"edu-{e.id}-courses", "Coursework: " + ", ".join(e.coursework)))
    for x in profile.experience:
        span = f"{x.start:%b %Y}" if x.start else "?"
        span += f" to {x.end:%b %Y}" if x.end else " to present"
        head = f"{x.title} at {x.company} ({span})"
        facts.append(Fact(f"exp-{x.id}", head + (f"; used {', '.join(x.skills)}" if x.skills else "")))
        facts += [Fact(f"exp-{x.id}-{i}", f"At {x.company} as {x.title}: {b}") for i, b in enumerate(x.bullets)]
    for p in profile.projects:
        facts.append(Fact(f"prj-{p.id}", f"Project {p.name}" + (f"; used {', '.join(p.skills)}" if p.skills else "")))
        facts += [Fact(f"prj-{p.id}-{i}", f"In project {p.name}: {b}") for i, b in enumerate(p.bullets)]
    if profile.skills:
        facts.append(
            Fact(
                "skills",
                "Skills: "
                + ", ".join(s.name + (f" ({s.years:g} years)" if s.years is not None else "") for s in profile.skills),
            )
        )
    for name, items in (("cert", profile.certifications), ("award", profile.awards)):
        label = "Certification" if name == "cert" else "Award"
        facts += [Fact(f"{name}-{i}", f"{label}: {v}") for i, v in enumerate(items)]
    if profile.languages:
        facts.append(Fact("languages", "Languages spoken: " + ", ".join(profile.languages)))
    return facts


def retrieve(facts: list[Fact], query: str, limit: int = 12) -> list[Fact]:
    """BM25 ranking. Small corpus, no embedding model needed; always keeps education and skills."""
    docs = [Counter(tokens(f.text)) for f in facts]
    if not docs:
        return []
    avg = sum(sum(d.values()) for d in docs) / len(docs) or 1
    df = Counter(t for d in docs for t in d)
    q = set(tokens(query))

    def score(d: Counter[str]) -> float:
        n = sum(d.values())
        return sum(
            math.log(1 + (len(docs) - df[t] + 0.5) / (df[t] + 0.5))
            * d[t]
            * 2.2
            / (d[t] + 1.2 * (0.25 + 0.75 * n / avg))
            for t in q
            if t in d
        )

    ranked = sorted(range(len(facts)), key=lambda i: -score(docs[i]))
    pinned = [i for i, f in enumerate(facts) if f.id == "skills" or (f.id.startswith("edu-") and f.id.count("-") == 1)]
    chosen = list(dict.fromkeys(pinned + ranked))[:limit]
    return [facts[i] for i in sorted(chosen)]


def all_skill_names(profile: ProfileData) -> list[str]:
    names = [s.name for s in profile.skills]
    for group in (*(x.skills for x in profile.experience), *(p.skills for p in profile.projects)):
        names += group
    return list(dict.fromkeys(names))
