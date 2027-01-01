"""Cover letters written from verified facts and rejected when they contain anything else."""

from __future__ import annotations

from datetime import date
from html import escape
from typing import Annotated

from pydantic import BaseModel, Field

from internagent.ai.service import AIService
from internagent.answers.grounding import ungrounded, writing_problems
from internagent.answers.resolver import Context
from internagent.documents.render import html_to_pdf
from internagent.profile.facts import profile_facts, retrieve
from internagent.profile.schema import ProfileData
from internagent.security.untrusted import UNTRUSTED_NOTICE, wrap


class CoverLetter(BaseModel):
    paragraphs: list[Annotated[str, Field(max_length=700)]] = Field(
        max_length=4, description="Three short body paragraphs without greeting or sign-off"
    )
    fact_ids: list[str] = Field(max_length=8)


SYSTEM = f"""You write the body of a short internship cover letter for the applicant, in first person.
Paragraph 1: the role, and one concrete reason the work matches what the applicant has done.
Paragraph 2: one or two specific experiences or projects from the facts that matter for this role.
Paragraph 3: one sentence closing the letter.
140 to 220 words in total. Plain, specific language. No cliches, no flattery, no list of keywords.
Use only facts given. Never claim a technology, number or achievement that is not in the facts, even if the posting wants it.
{UNTRUSTED_NOTICE}"""


async def write_cover_letter(ai: AIService, profile: ProfileData, ctx: Context) -> str:
    """Raises AIInvalid when no attempt passes the grounding checks."""
    facts = retrieve(profile_facts(profile), f"{ctx.title} {ctx.description}", 14)
    listed = "\n".join(f"[{f.id}] {f.text}" for f in facts)
    plain, ids = "\n".join(f.text for f in facts), {f.id for f in facts}
    posting = f"{ctx.title} at {ctx.company}\n{ctx.description[:3500]}"

    def check(out: CoverLetter) -> None:
        text = "\n".join(out.paragraphs)
        words = len(text.split())
        if words < 90:
            raise ValueError(f"the letter has {words} words; write 140 to 220")
        if bad := ungrounded(text, f"{plain}\n{ctx.title} at {ctx.company}", posting):
            raise ValueError(f"these are not in the applicant facts, remove them: {', '.join(bad[:8])}")
        if problem := writing_problems(text, max_words=300):
            raise ValueError(problem)
        if not set(out.fact_ids) & ids:
            raise ValueError("cite the fact IDs used")

    result = await ai.run(
        "cover_letter",
        SYSTEM,
        f"Applicant facts:\n{listed}\n\nPosting:\n{wrap('posting', posting, 4000)}",
        CoverLetter,
        check=check,
        cache_key=f"{listed}|{posting}",
        max_tokens=900,
    )
    body = "\n\n".join(p.strip() for p in result.value.paragraphs)
    return f"Dear {ctx.company} hiring team,\n\n{body}\n\nSincerely,\n{profile.personal.full_name}"


async def letter_pdf(text: str, profile: ProfileData) -> bytes:
    p, today = profile.personal, date.today()
    head = f"<p><b>{escape(p.full_name)}</b><br>{escape(' | '.join(v for v in (p.email, p.phone) if v))}</p><p>{today:%B} {today.day}, {today.year}</p>"
    return await html_to_pdf(
        head + "".join(f"<p>{escape(block).replace(chr(10), '<br>')}</p>" for block in text.split("\n\n"))
    )
