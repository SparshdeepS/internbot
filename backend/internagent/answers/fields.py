"""Description of one question on a form, independent of the platform it came from."""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field
from typing import Any

CHOICE_KINDS = {"select", "combobox", "radio", "button_group"}


@dataclass
class FormField:
    key: str  # stable within a page; used to locate the element again
    label: str
    kind: str  # text textarea email tel url number date month select combobox radio button_group checkbox checkbox_group file
    required: bool = False
    options: list[str] = field(default_factory=list)
    max_length: int | None = None
    section: str = ""
    section_index: int = 0  # position among repeated sections (employment entry 0, 1, ...)
    help: str = ""
    name: str = ""
    autocomplete: str = ""
    value: Any = None

    @property
    def question(self) -> str:
        return re.sub(r"\s+", " ", re.sub(r"[*✱]|\(required\)|\(optional\)", "", self.label, flags=re.I)).strip()

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class Answer:
    value: Any  # str, list[str] for checkbox groups, bool for single checkboxes, None to leave blank
    source: str  # approved | profile | policy | ai | ai_fallback | document | blank
    detail: str = ""
    confidence: float = 1.0


@dataclass
class Unresolved:
    reason: str
    category: str = "unknown"  # sensitive category name, "unknown", "ai" or "option"
    suggestion: Any = None


def _norm(text: str) -> str:
    return " ".join(re.sub(r"[^a-z0-9+#.]+", " ", str(text).lower().replace("’", "'").replace("'", "")).split())


_DECLINE = re.compile(
    r"(?:prefer|choose|wish|want|like|elect)\s+not|(?:do not|don.?t|not)\s+(?:wish|want|care)\s+to|declin|not (?:to )?(?:say|answer|disclos|specif|self.?identif)",
    re.I,
)

_SYNONYMS = [
    {
        "bachelor",
        "bachelors",
        "bachelors degree",
        "bachelor degree",
        "undergraduate",
        "bs",
        "b.s.",
        "b.s",
        "ba",
        "b.a.",
        "bachelor of science",
        "bachelor of arts",
        "bachelor of engineering",
        "bachelors degree or equivalent",
    },
    {"master", "masters", "masters degree", "ms", "m.s.", "m.s", "master of science", "master of arts", "graduate"},
    {"phd", "ph.d.", "ph.d", "doctorate", "doctoral", "doctor of philosophy ph.d.", "doctor of philosophy"},
    {"associate", "associates", "associates degree", "associate degree"},
    {"high school", "high school diploma", "high_school"},
    {"united states", "united states of america", "usa", "us", "u.s.", "u.s.a.", "united states +1"},
    {"united kingdom", "uk", "great britain", "united kingdom of great britain and northern ireland"},
    {"male", "man"},
    {"female", "woman"},
    {"yes", "true"},
    {"no", "false"},
]


def match_option(value: str, options: list[str]) -> str | None:
    """Pick the one option that means `value`. Returns None when there is no match or it is ambiguous."""
    wanted = _norm(value)
    if not wanted:
        return None
    table = [(o, _norm(o)) for o in options]
    exact = [o for o, n in table if n == wanted]
    if exact:
        return exact[0]
    for group in _SYNONYMS:
        if wanted in group:
            hits = [o for o, n in table if n in group]
            if len(hits) == 1:
                return hits[0]
            if hits:
                return None
    if wanted in ("yes", "no"):
        hits = [o for o, n in table if re.match(rf"{wanted}\b", n)]
        return hits[0] if len(hits) == 1 else None
    # "May 2028" inside "Spring 2028 (May 2028)"; "University of X" inside "University of X - Main Campus".
    if len(wanted) >= 3:
        hits = [o for o, n in table if re.search(rf"(?<!\w){re.escape(wanted)}(?!\w)", n)]
        if len(hits) == 1:
            return hits[0]
    if len(wanted) > 8 and not hits:
        hits = [o for o, n in table if len(n) > 5 and re.search(rf"(?<!\w){re.escape(n)}(?!\w)", wanted)]
        if len(hits) == 1:
            return hits[0]
    return None


def declines(value: str) -> bool:
    """Whether a stored answer means "prefer not to say"."""
    return bool(_DECLINE.search(value))


def decline_option(options: list[str]) -> str | None:
    hits = [o for o in options if _DECLINE.search(o)]
    return hits[0] if hits else None
