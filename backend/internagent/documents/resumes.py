"""Résumé storage, selection and optional tailoring."""

from __future__ import annotations

import re
from collections import Counter
from html import escape

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from internagent.blobs import put_blob
from internagent.db.models import Resume
from internagent.documents.render import html_to_pdf
from internagent.profile.facts import tokens
from internagent.profile.resume_parser import extract_text
from internagent.profile.schema import ProfileData


def safe_filename(name: str) -> str:
    stem = re.sub(r"[^\w.-]+", "_", name.rsplit("/", 1)[-1].rsplit("\\", 1)[-1]).strip("._") or "resume"
    return (stem if stem.lower().endswith(".pdf") else stem + ".pdf")[-120:]


def add_resume(
    session: Session, name: str, filename: str, data: bytes, keywords: list[str], default: bool = False
) -> Resume:
    text = extract_text(data)
    first = session.scalar(select(Resume.id).limit(1)) is None
    if default and not first:
        session.execute(update(Resume).values(is_default=False))
    row = Resume(
        name=name,
        filename=safe_filename(filename),
        keywords=keywords,
        text=text,
        is_default=default or first,
        blob_id=put_blob(session, data, "application/pdf").id,
    )
    session.add(row)
    session.flush()
    return row


def select_resume(resumes: list[Resume], title: str, description: str) -> tuple[Resume, str] | None:
    """Keywords in the title dominate, then keywords in the description, then overall word overlap."""
    if not resumes:
        return None
    job = Counter(tokens(f"{title} {description}"))

    def has(word: str, text: str) -> bool:
        return re.search(rf"(?<!\w){re.escape(word)}(?!\w)", text, re.I) is not None

    scored = []
    for r in resumes:
        in_title = [k for k in r.keywords if has(k, title)]
        in_body = [k for k in r.keywords if k not in in_title and has(k, description)]
        words = set(tokens(r.text))
        overlap = sum(1 for t in job if t in words) / (len(job) or 1)
        scored.append(
            (
                10 * len(in_title) + 2 * len(in_body) / (len(r.keywords) or 1) + 3 * overlap + 0.05 * r.is_default,
                r,
                in_title or in_body,
            )
        )
    _, best, hits = max(scored, key=lambda s: s[0])
    return best, f"matches {', '.join(hits[:4])}" if hits else "closest overall match" if len(
        resumes
    ) > 1 else "your only résumé"


def tailored_html(profile: ProfileData, title: str, description: str, max_bullets: int = 4) -> str:
    """Reorder verified content by relevance. Every line is copied verbatim; nothing is rewritten."""
    job = Counter(tokens(f"{title} {title} {description}"))

    def relevance(text: str) -> float:
        words = set(tokens(text))
        return sum(min(job[w], 3) for w in words if w in job) / (len(words) ** 0.5 or 1)

    def bullets(items: list[str]) -> str:
        keep = sorted(sorted(items, key=relevance, reverse=True)[:max_bullets], key=relevance, reverse=True)
        return "<ul>" + "".join(f"<li>• {escape(b)}</li>" for b in keep) + "</ul>" if keep else ""

    p, links = profile.personal, profile.links
    contact = [
        p.email,
        p.phone,
        ", ".join(v for v in (p.address.city, p.address.state) if v),
        links.linkedin,
        links.github,
        links.portfolio,
    ]
    out = [
        f"<h1>{escape(p.full_name)}</h1><div class=contact>{' &nbsp;|&nbsp; '.join(escape(c) for c in contact if c)}</div>"
    ]
    if profile.education:
        out.append("<h2>Education</h2>")
        for e in profile.education:
            when = f"{e.graduation:%b %Y}" if e.graduation else ""
            detail = ", ".join(
                filter(
                    None,
                    [
                        e.degree or e.degree_level.replace("_", " ").title(),
                        *e.majors,
                        "Minor in " + ", ".join(e.minors) if e.minors else "",
                        f"GPA {e.gpa}/{e.gpa_scale:g}" if e.gpa else "",
                    ],
                )
            )
            courses = sorted(e.coursework, key=relevance, reverse=True)
            out.append(
                f"<div class=entry><div class=row><b>{escape(e.school)}</b><span>{when}</span></div>{escape(detail)}"
                + (f"<br>Coursework: {escape(', '.join(courses[:8]))}" if courses else "")
                + "</div>"
            )
    if profile.skills:
        names = sorted((s.name for s in profile.skills), key=relevance, reverse=True)
        out.append(f"<h2>Skills</h2><div>{escape(', '.join(names))}</div>")
    if profile.experience:
        out.append("<h2>Experience</h2>")
        for x in sorted(profile.experience, key=lambda x: (x.end is None, x.end or x.start, x.start), reverse=True):  # type: ignore[arg-type,return-value]
            span = f"{x.start:%b %Y}" if x.start else ""
            span += f" to {x.end:%b %Y}" if x.end else " to present" if x.start else ""
            out.append(
                f"<div class=entry><div class=row><span><b>{escape(x.title)}</b>, {escape(x.company)}</span><span>{span}</span></div>{bullets(x.bullets)}</div>"
            )
    if profile.projects:
        out.append("<h2>Projects</h2>")
        ranked = sorted(
            profile.projects, key=lambda q: relevance(" ".join([q.name, *q.skills, *q.bullets])), reverse=True
        )
        for q in ranked[:4]:
            used = f" ({escape(', '.join(q.skills))})" if q.skills else ""
            out.append(f"<div class=entry><b>{escape(q.name)}</b>{used}{bullets(q.bullets)}</div>")
    for heading, items in (("Certifications", profile.certifications), ("Awards", profile.awards)):
        if items:
            out.append(f"<h2>{heading}</h2><ul>" + "".join(f"<li>• {escape(i)}</li>" for i in items) + "</ul>")
    return "".join(out)


async def tailor_resume(profile: ProfileData, title: str, description: str) -> bytes:
    return await html_to_pdf(tailored_html(profile, title, description))
