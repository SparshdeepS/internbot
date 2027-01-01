"""Extract text and a *suggested* profile from a résumé PDF.

Suggestions are never saved automatically: the applicant reviews them in the dashboard first.
Everything here is deterministic; layouts it cannot read are left blank rather than guessed.
"""

from __future__ import annotations

import io
import re
from datetime import date

from pypdf import PdfReader
from pypdf.errors import PyPdfError

from internagent.profile.schema import Education, Experience, Links, Personal, ProfileData, Project, Skill

MAX_BYTES, MAX_PAGES = 10 * 1024 * 1024, 12
_MONTHS = {m: i for i, m in enumerate("jan feb mar apr may jun jul aug sep oct nov dec".split(), 1)}
_DATE = r"(?:(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.?\s+\d{4}|\d{1,2}/\d{4})"
_RANGE = re.compile(rf"({_DATE})\s*(?:-|–|—|to)\s*({_DATE}|present|current|now)", re.I)
_SECTIONS = {
    "education": r"education",
    "experience": r"(?:work |professional |relevant |research )?experience|employment(?: history)?",
    "projects": r"(?:personal |selected |academic |technical )?projects",
    "skills": r"(?:technical )?skills(?: (?:&|and) \w+)?|technologies",
    "certifications": r"certifications?(?: (?:&|and) \w+)?",
    "awards": r"(?:honors?|awards?|achievements?)(?: (?:&|and) (?:honors?|awards?|achievements?))?",
    "other": r"summary|objective|activities|leadership(?: .*)?|publications|interests|volunteer(?:ing)?|languages",
}
_BULLET = re.compile(r"^\s*[•●▪◦‣∙\-–*]\s*")


class ResumeError(ValueError):
    pass


def extract_text(data: bytes) -> str:
    if len(data) > MAX_BYTES:
        raise ResumeError("The résumé is larger than 10 MB")
    if not data.startswith(b"%PDF-"):
        raise ResumeError("Only PDF résumés are supported")
    try:
        reader = PdfReader(io.BytesIO(data))
        if reader.is_encrypted:
            raise ResumeError("The PDF is password protected")
        if len(reader.pages) > MAX_PAGES:
            raise ResumeError(f"The PDF has more than {MAX_PAGES} pages")
        text = "\n".join(page.extract_text() or "" for page in reader.pages)
    except PyPdfError as exc:
        raise ResumeError(f"The PDF could not be read: {exc}") from exc
    if len(text.strip()) < 50:
        raise ResumeError("No text found. The PDF may be a scan; export it from a word processor instead")
    return text


def _parse_date(text: str, end_of_range: bool = False) -> date | None:
    text = text.strip().lower()
    if m := re.match(r"([a-z]{3})[a-z]*\.?\s+(\d{4})", text):
        return date(int(m[2]), _MONTHS[m[1]], 1) if m[1] in _MONTHS else None
    if m := re.match(r"(\d{1,2})/(\d{4})", text):
        return date(int(m[2]), int(m[1]), 1) if 1 <= int(m[1]) <= 12 else None
    return None


def _split_sections(lines: list[str]) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {"header": []}
    current = "header"
    for line in lines:
        bare = line.strip().strip(":").strip()
        for name, pattern in _SECTIONS.items():
            if len(bare) < 45 and re.fullmatch(pattern, bare, re.I):
                current = name
                out.setdefault(current, [])
                break
        else:
            out.setdefault(current, []).append(line)
    return out


def _entries(lines: list[str]) -> list[tuple[list[str], list[str]]]:
    """Group lines into (heading lines, bullets). A heading after bullets starts a new entry."""
    entries: list[tuple[list[str], list[str]]] = []
    for line in filter(str.strip, lines):
        if _BULLET.match(line):
            if not entries:
                entries.append(([], []))
            entries[-1][1].append(_BULLET.sub("", line).strip())
        elif entries and entries[-1][1]:
            last = entries[-1][1][-1]
            # Wrapped bullet text: starts lowercase, or the previous line clearly did not end.
            if line.strip()[0].islower() or last.endswith((",", " and", " the", " of", " to", " with")):
                entries[-1][1][-1] = f"{last} {line.strip()}"
            else:
                entries.append(([line.strip()], []))
        elif entries:
            entries[-1][0].append(line.strip())
        else:
            entries.append(([line.strip()], []))
    return entries


def _heading(heads: list[str]) -> tuple[str, str, date | None, date | None]:
    start = end = None
    cleaned = []
    for h in heads:
        if m := _RANGE.search(h):
            start, end = _parse_date(m[1]), _parse_date(m[2])
            h = (h[: m.start()] + h[m.end() :]).strip(" |,-–—\t")
        if h:
            cleaned.append(h)
    parts = [p.strip() for p in re.split(r"\s+[|–—]\s+|\s{3,}|\t", cleaned[0])] if cleaned else []
    first = parts[0] if parts else ""
    second = parts[1] if len(parts) > 1 else (cleaned[1] if len(cleaned) > 1 else "")
    if not second and (m := re.match(r"([^,]+),\s+(.+)", first)):  # "Research Intern, Robotics Lab"
        first, second = m[1].strip(), m[2].strip()
    return first, second, start, end


def suggest_profile(text: str) -> ProfileData:
    lines = [ln.rstrip() for ln in text.splitlines()]
    sections = _split_sections(lines)
    header = [ln.strip() for ln in sections["header"] if ln.strip()]
    profile = ProfileData()

    email = re.search(r"[\w.+-]+@[\w-]+\.[\w.-]+\w", text)
    phone = re.search(r"(?:\+\d{1,3}[\s.-]?)?\(?\d{3}\)?[\s.-]?\d{3}[\s.-]?\d{4}", "\n".join(header))
    profile.personal = Personal(email=email[0] if email else "", phone=phone[0].strip() if phone else "")
    if header and re.fullmatch(r"[^\W\d_][\w.'\-]*(?:\s+[^\W\d_][\w.'\-]*){1,3}", header[0]):
        names = header[0].split()
        names = [n.title() if n.isupper() else n for n in names]
        profile.personal.first_name, profile.personal.last_name = names[0], names[-1]
        profile.personal.middle_name = " ".join(names[1:-1])

    def link(pattern: str) -> str:
        m = re.search(pattern, text, re.I)
        return f"https://{m[0].removeprefix('https://').removeprefix('http://').rstrip('/')}" if m else ""

    profile.links = Links(
        linkedin=link(r"(?:https?://)?(?:www\.)?linkedin\.com/in/[\w-]+"),
        github=link(r"(?:https?://)?(?:www\.)?github\.com/[\w-]+"),
    )

    edu = "\n".join(sections.get("education", []))
    school = re.search(r"^.*\b(?:University|College|Institute|Polytechnic|School)\b.*$", edu, re.M)
    if school:
        name = re.split(r"\s+[|–—]\s+|\s{3,}|\t|,\s*(?=[A-Z][a-z]+,?\s*[A-Z]{2}\b)", _RANGE.sub("", school[0]))[0]
        name = re.sub(rf"(?:expected\s+)?{_DATE}.*$", "", name, flags=re.I)
        entry = Education(school=name.strip(" ,|"))
        levels = (
            ("phd", r"ph\.?d|doctor"),
            ("master", r"master|\bm\.?\s?s\b|\bm\.?\s?eng"),
            ("bachelor", r"bachelor|\bb\.?\s?s\b|\bb\.?\s?a\b"),
            ("associate", r"associate"),
        )
        entry.degree_level = next((lv for lv, p in levels if re.search(p, edu, re.I)), "other")  # type: ignore[misc]
        if m := re.search(
            r"((?:bachelor|master|doctor|associate)[^,\n|]*?|[BM]\.?\s?(?:S|A|Eng)\.?)\s+in\s+([A-Z][\w &]+)", edu
        ):
            entry.degree, entry.majors = m[1].strip(), [m[2].strip()]
        if m := re.search(r"minor(?:\s+in|:)\s+([A-Z][\w &]+)", edu, re.I):
            entry.minors = [m[1].strip()]
        if m := re.search(r"gpa:?\s*(\d\.\d{1,2})(?:\s*/\s*(\d(?:\.\d+)?))?", edu, re.I):
            entry.gpa, entry.gpa_scale = float(m[1]), float(m[2] or 4.0)
        found = [d for d in (_parse_date(x) for x in re.findall(_DATE, edu, re.I)) if d]
        entry.graduation = max(found, default=None)
        if m := re.search(r"(?:relevant )?coursework:?\s*(.+(?:\n(?![A-Z][^,]*$).+)*)", edu, re.I):
            entry.coursework = [c.strip(" .\n") for c in m[1].replace("\n", " ").split(",") if c.strip()]
        profile.education = [entry]

    for heads, bullets in _entries(sections.get("experience", [])):
        first, second, start, end = _heading(heads)
        if first and (second or bullets):
            role = re.compile(
                r"\b(intern|engineer|developer|assistant|analyst|manager|lead|tutor|fellow|scientist|designer|consultant)\b",
                re.I,
            )
            title, company = (first, second) if role.search(first) or not role.search(second) else (second, first)
            profile.experience.append(Experience(title=title, company=company, start=start, end=end, bullets=bullets))
    for heads, bullets in _entries(sections.get("projects", [])):
        used = re.search(r"\s*\(([^()]*,[^()]*)\)\s*$", heads[0]) if heads else None  # "ChessCoach (React, FastAPI)"
        if used:
            heads = [heads[0][: used.start()] + " | " + used[1], *heads[1:]]
        first, second, *_ = _heading(heads)
        if first:
            skills = [s.strip() for s in second.split(",")] if second.count(",") else []
            profile.projects.append(Project(name=first, bullets=bullets, skills=skills))
    skill_names: list[str] = []
    for line in sections.get("skills", []):
        line = _BULLET.sub("", line)
        skill_names += [s.strip(" .") for s in re.split(r"[,;|•]", line.split(":", 1)[-1])]
    profile.skills = [Skill(name=n) for n in dict.fromkeys(skill_names) if 0 < len(n) <= 40]
    for key in ("certifications", "awards"):
        setattr(profile, key, [_BULLET.sub("", ln).strip() for ln in sections.get(key, []) if ln.strip()])
    return profile
