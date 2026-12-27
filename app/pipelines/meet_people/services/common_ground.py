"""What the user and a person really share, and whether the person said they
are happy to be contacted. A model may suggest common ground; code keeps a
pair only when `yours` is in the user's confirmed profile and `theirs` in the
person's own data. open_to_talk is only ever an exact quote."""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from app.models.profile import Profile
from app.pipelines.meet_people.schemas.meet import Candidate, CommonGround, OpenToTalk
from app.pipelines.meet_people.schemas.sourcing import SourcingPlan
from app.schemas.resume import ResumeParseResult

MAX_COMMON = 3
MAX_SKILLS = 20
MAX_WORK = 4
MAX_EDUCATION = 3
MAX_TEXT = 160
MAX_PAIR = 80
MAX_QUOTE = 300
KINDS = ("same_problem", "same_place", "same_school", "same_work", "you_can_help")

_EMAIL = re.compile(r"\S+@\S+")
# Nine digits or more, so that years and date ranges stay.
_PHONE = re.compile(r"\+?\(?\d(?:[\s().-]?\d){8,}")
_WORD = re.compile(r"[^\W_]{4,}")
_GLUE = frozenset(
    {
        "both", "share", "shares", "also", "same", "your", "yours", "they", "their", "work",
        "works", "worked", "built", "build", "builds", "with", "have", "from", "that", "this",
        "studied", "live", "lives", "based", "help", "them", "could", "about",
    }
)  # fmt: skip
_INVITES = re.compile(
    r"(happy to (?:chat|talk|connect|hear|help|meet)|feel free to (?:reach|contact|message|email)"
    r"|open to (?:coffee )?(?:chats|talking|conversations)|dms? (?:are )?(?:always )?open"
    r"|reach out to me|always up for a (?:chat|coffee))",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class Work:
    title: str = ""
    company: str = ""
    description: str = ""
    dates: str = ""


@dataclass(frozen=True)
class School:
    institution: str = ""
    degree: str = ""
    field: str = ""
    dates: str = ""


@dataclass(frozen=True)
class ProfileFacts:
    """The user's confirmed profile, without their name, email or phone."""

    location: str = ""
    skills: tuple[str, ...] = ()
    summary: str = ""
    work: tuple[Work, ...] = field(default=())
    education: tuple[School, ...] = field(default=())

    def __bool__(self) -> bool:
        return bool(self.location or self.skills or self.summary or self.work or self.education)

    def values(self) -> list[str]:
        out = [self.location, *self.skills, self.summary]
        for w in self.work:
            out += [w.title, w.company, w.description, w.dates]
        for s in self.education:
            out += [s.institution, s.degree, s.field, s.dates]
        return [v for v in out if v]

    def lines(self) -> str:
        rows = [
            ("LOCATION", self.location),
            ("SKILLS", ", ".join(self.skills)),
            ("SUMMARY", self.summary),
            *(("WORK", " | ".join(filter(None, vars(w).values()))) for w in self.work),
            *(("EDUCATION", " | ".join(filter(None, vars(s).values()))) for s in self.education),
        ]
        return "\n".join(f"{label}: {value}" for label, value in rows if value)


def _clean(text: str | None, limit: int) -> str:
    text = _PHONE.sub("", _EMAIL.sub("", text or ""))
    return " ".join(text.split())[:limit]


def _dates(start: str | None, end: str | None) -> str:
    return _clean(" to ".join(filter(None, [start, end])), 60)


def profile_facts(profile: Profile | None) -> ProfileFacts:
    if profile is None:
        return ProfileFacts()
    resume = ResumeParseResult.model_validate(profile.resume_parsed_json or {})
    return ProfileFacts(
        location=_clean(profile.location or resume.location, 120),
        skills=tuple(filter(None, (_clean(s, 60) for s in resume.skills[:MAX_SKILLS]))),
        summary=_clean(resume.summary, 500),
        work=tuple(
            Work(
                _clean(e.title, 80),
                _clean(e.company, 80),
                _clean(e.description, 300),
                _dates(e.start_date, e.end_date),
            )
            for e in resume.work_history[:MAX_WORK]
        ),
        education=tuple(
            School(
                _clean(e.institution, 100),
                _clean(e.degree, 60),
                _clean(e.field, 60),
                _dates(e.start_date, e.end_date),
            )
            for e in resume.education[:MAX_EDUCATION]
        ),
    )


def _norm(text: str) -> str:
    return " ".join(text.casefold().split())


def contains(text: str, phrase: str) -> bool:
    """The phrase is in the text as whole words, whatever its case."""
    phrase = _norm(phrase)
    if len(phrase) < 2:
        return False
    return re.search(rf"(?<!\w){re.escape(phrase)}(?!\w)", _norm(text)) is not None


def _person_data(person: Candidate) -> list[str]:
    parts = [person.title, person.org, person.place, person.context]
    return [p for p in (*parts, *(s.quote for s in person.sources)) if p]


def _only_a_job_title(yours: str, theirs: str, person: Candidate, me: ProfileFacts) -> bool:
    if not person.title or not contains(person.title, theirs):
        return False
    return any(w.title and (contains(w.title, yours) or contains(yours, w.title)) for w in me.work)


def _text(said: str, *, yours: str, theirs: str, name: str) -> str:
    """The model's sentence when it keeps to the two quotes, else code's own."""
    said = " ".join(said.split())[:MAX_TEXT]
    words = {w for w in _WORD.findall(said.casefold()) if w not in _GLUE}
    allowed = set(_WORD.findall(f"{yours} {theirs} {name}".casefold()))
    numbers = set(re.findall(r"\d+", said)) - set(re.findall(r"\d+", f"{yours} {theirs}"))
    if said and words and not numbers and len(words & allowed) * 5 >= len(words) * 3:
        return said
    first = name.split()[0] if name.split() else name
    return f"Your profile says {yours}. {first}'s page says {theirs}."[:MAX_TEXT]


def checked(given: list[dict], person: Candidate, me: ProfileFacts) -> list[CommonGround]:
    """The model's pairs that the facts on both sides bear out."""
    kept: list[CommonGround] = []
    seen: set[tuple[str, str]] = set()
    for item in given:
        kind = str(item.get("kind") or "")
        yours = " ".join(str(item.get("yours") or "").split()).strip(" \"'.")[:MAX_PAIR]
        theirs = " ".join(str(item.get("theirs") or "").split()).strip(" \"'.")[:MAX_PAIR]
        key = (_norm(yours), _norm(theirs))
        if kind not in KINDS or key in seen:
            continue
        if not any(contains(v, yours) for v in me.values()):
            continue
        if not any(contains(v, theirs) for v in _person_data(person)):
            continue
        if contains(person.name, theirs) or _only_a_job_title(yours, theirs, person, me):
            continue
        seen.add(key)
        text = _text(str(item.get("text") or ""), yours=yours, theirs=theirs, name=person.name)
        kept.append(CommonGround(kind=kind, yours=yours, theirs=theirs, text=text))
        if len(kept) == MAX_COMMON:
            break
    return kept


def from_code(person: Candidate, me: ProfileFacts, plan: SourcingPlan | None) -> list[CommonGround]:
    """Only what code can prove: the same place, school, skill or topic word."""
    data = _person_data(person)
    found: list[CommonGround] = []
    first = person.name.split()[0]

    def has(phrase: str) -> bool:
        return any(contains(v, phrase) for v in data)

    city = me.location.split(",")[0].strip()
    if city and any(
        contains(v, city) for v in (person.place or "", *(s.quote for s in person.sources))
    ):
        found.append(
            CommonGround(
                kind="same_place",
                yours=city,
                theirs=city,
                text=f"You and {first} are both in {city}.",
            )
        )
    for school in me.education:
        if len(school.institution) > 3 and has(school.institution):
            found.append(
                CommonGround(
                    kind="same_school",
                    yours=school.institution,
                    theirs=school.institution,
                    text=f"{school.institution} is on your profile and on {first}'s page.",
                )
            )
            break
    topics = [t for t in (plan.topics if plan else []) if any(contains(v, t) for v in me.values())]
    for kind, words in (("same_problem", topics), ("same_work", me.skills)):
        word = next((w for w in words if has(w)), None)
        if word and all(_norm(word) != _norm(f.theirs) for f in found):
            found.append(
                CommonGround(
                    kind=kind,
                    yours=word,
                    theirs=word,
                    text=f"{word} is on your profile and on {first}'s page.",
                )
            )
    return found[:MAX_COMMON]


def open_to_talk(person: Candidate) -> OpenToTalk | None:
    """Sourcing's quote, else a sentence of the person's own context that says
    so in plain words. Never inferred."""
    if person.open_to_talk is not None:
        return person.open_to_talk
    url = person.links.github or (person.sources[0].url if person.sources else None)
    if not url:
        return None
    for line in re.split(r"\n|(?<=[.!?])\s", person.context or ""):
        if _INVITES.search(line):
            return OpenToTalk(quote=line.strip().lstrip("- ")[:MAX_QUOTE], source_url=url)
    return None
