"""Turns the applicant's own description of what they want into words to look for in job titles."""

from __future__ import annotations

import re

from pydantic import BaseModel, Field

from internagent.ai.service import AIService


class TitleWords(BaseModel):
    words: list[str] = Field(max_length=20, description="Words or short phrases found in matching job titles")


SYSTEM = """An applicant describes the internships they want. Give 5 to 12 words or short phrases that appear in the
job titles of such internships, the most typical first. Use the shortest form that still says what the work is:
"marketing", not "digital marketing"; "backend", not "backend engineering"; "robotics", not "robotic systems". Two words only when one would be too broad,
for example "data science" or "social media". Include common other names for the same work.
Never include: intern, internship, co-op, student, a season, a year, a company, a place, a pay rate, or anything the
applicant says they do not want. Avoid words so broad that they fit any job, such as "engineer" or "analyst" alone."""

_NOISE = re.compile(
    r"\b(intern(?:ship)?s?|co-?ops?|students?|spring|summer|fall|autumn|winter|20\d\d|remote|hybrid)\b", re.I
)
_BROAD = {"engineer", "engineering", "analyst", "developer", "associate", "assistant", "technology", "tech", "manager"}


def clean(words: list[str]) -> list[str]:
    """Small models repeat themselves and add "intern". Such a word would match every listing."""
    out: list[str] = []
    for word in words:
        w = " ".join(_NOISE.sub(" ", word.lower()).split()).strip(" -,.;:/")
        if 1 < len(w) <= 40 and len(w.split()) <= 3 and w not in _BROAD and w not in out:
            out.append(w)
    # "healthcare data engineering" finds nothing that "data engineering" does not.
    return [w for w in out if not any(o != w and f" {o} " in f" {w} " for o in out)][:15]


def _usable(answer: TitleWords) -> None:
    if not clean(answer.words):
        raise ValueError("give at least one specific word that appears in job titles")


async def title_words(ai: AIService, text: str) -> list[str]:
    result = await ai.run(
        "title_words",
        SYSTEM,
        f"What the applicant wants:\n{text}",
        TitleWords,
        check=_usable,
        cache_key=text,
        max_tokens=1200,
    )
    return clean(result.value.words)
