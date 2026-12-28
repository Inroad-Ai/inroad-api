"""Who to contact at a company about one role: the person the posting itself
names first, then whoever usually decides on that hire at a company of this
size (a founder at a small company, the head of the function at a mid-size
one, a recruiter at a large one). Deterministic and explained: every pick
carries the reason shown to the user, and nobody is picked on a guess."""

from __future__ import annotations

import re
from dataclasses import dataclass
from enum import StrEnum

from app.schemas.dossier import Person, PersonRole, RolePosting, SourcedLeader
from app.services import career_fields
from app.services.match_fit import role_families

MAX_PICKS = 3


class CompanySize(StrEnum):
    SMALL = "small"
    MID = "mid"
    LARGE = "large"
    UNKNOWN = "unknown"


@dataclass(frozen=True)
class ContactPick:
    person: Person
    reason: str


@dataclass(frozen=True)
class ContactChoice:
    picks: list[ContactPick]
    # What to search for when nobody here fits: the posting's own "reports
    # to" title when it gives one, else the usual contact for the size.
    search_title: str
    # The picks are only ways in: nobody found would decide on this hire.
    fallback: bool = False


_WORD = re.compile(r"[a-z0-9]+")


def _set(words: str) -> frozenset[str]:
    return frozenset(words.split())


_ACRONYMS = {
    "cto": "chief technology officer",
    "ceo": "chief executive officer",
    "coo": "chief operating officer",
    "cpo": "chief product officer",
    "cfo": "chief financial officer",
    "cdo": "chief data officer",
    "vp": "vice president",
}
_FILLER = frozenset({"of", "the", "and", "for", "a", "an", "our"})
_PEOPLE_TEAM_WORDS = _set("hr people human resources talent")
_DEPARTMENT_WORDS: dict[str, frozenset[str]] = {
    "engineering": _set(
        "engineering engineer engineers technology technical tech software platform "
        "infrastructure developer development devops architect architecture cto"
    ),
    "data": _set("data analytics ml ai science scientist intelligence cdo"),
    "design": _set("design designer ux ui creative"),
    "product": _set("product cpo"),
    "sales": _set("sales revenue commercial business partnerships cro"),
    "support": _set("support success customer service"),
    "finance": _set("finance financial accounting accounts accountant controller treasury cfo"),
    "marketing": _set("marketing brand communications content growth cmo"),
    "legal": _set("legal counsel compliance"),
    "operations": _set("operations operational supply logistics procurement plant facilities coo"),
    "healthcare": _set("nursing nurse clinical medical care patient pharmacy matron"),
    "education": _set("school academic education teaching principal headteacher faculty"),
    "people": _PEOPLE_TEAM_WORDS,
    # A job of no known kind has no team of its own: only a recruiter, the people
    # team or a founder can be named for it.
    "general": frozenset(),
}
_FAMILY_DEPARTMENT = {
    "data_analysis": "data",
    "ml": "data",
    "design": "design",
    "product": "product",
    "sales": "sales",
    "support": "support",
}
_FIELD_DEPARTMENT = {
    "software": "engineering",
    "civil_engineering": "engineering",
    "mechanical_engineering": "engineering",
    "electrical_engineering": "engineering",
    "chemical_engineering": "engineering",
    "other_engineering": "engineering",
    "data": "data",
    "product": "product",
    "design": "design",
    "sales": "sales",
    "support": "support",
    "finance": "finance",
    "marketing": "marketing",
    "legal": "legal",
    "operations": "operations",
    "trades": "operations",
    "nursing": "healthcare",
    "medicine": "healthcare",
    "allied_health": "healthcare",
    "education": "education",
    "hr": "people",
}
_RECRUITING = _set("recruiter recruiting recruitment talent sourcer acquisition")
_PEOPLE_TEAM = _set("hr people human resources")


class _Rank(StrEnum):
    FOUNDER = "founder"
    CHIEF = "chief"
    HEAD = "head"
    MANAGER = "manager"
    RECRUITER = "recruiter"
    PEOPLE = "people"
    OTHER = "other"


# How likely each kind of person decides on or handles the hire, by size.
_WEIGHT: dict[_Rank, dict[CompanySize, int]] = {
    _Rank.FOUNDER: {
        CompanySize.SMALL: 30,
        CompanySize.UNKNOWN: 20,
        CompanySize.MID: 8,
        CompanySize.LARGE: 0,
    },
    _Rank.CHIEF: {
        CompanySize.SMALL: 28,
        CompanySize.UNKNOWN: 22,
        CompanySize.MID: 20,
        CompanySize.LARGE: 6,
    },
    _Rank.HEAD: {
        CompanySize.SMALL: 20,
        CompanySize.UNKNOWN: 24,
        CompanySize.MID: 30,
        CompanySize.LARGE: 22,
    },
    _Rank.MANAGER: {
        CompanySize.SMALL: 15,
        CompanySize.UNKNOWN: 18,
        CompanySize.MID: 26,
        CompanySize.LARGE: 24,
    },
    _Rank.RECRUITER: {
        CompanySize.SMALL: 10,
        CompanySize.UNKNOWN: 20,
        CompanySize.MID: 25,
        CompanySize.LARGE: 30,
    },
    _Rank.PEOPLE: {
        CompanySize.SMALL: 6,
        CompanySize.UNKNOWN: 12,
        CompanySize.MID: 15,
        CompanySize.LARGE: 18,
    },
}
# Open roles that say a company is past the startup stage when no size is stated.
_MID_OPENINGS = 15
_LARGE_OPENINGS = 50
# A startup has a founder or two and a CTO; a page listing a COO, CFO, CRO,
# general counsel and more is a company with layers (Deel lists 7).
_MID_EXECUTIVES = 4
_LARGE_EXECUTIVES = 6
_NAMED_BY_POSTING = 100
_REPORTS_TO_MATCH = 90


def company_size(
    text: str | None, open_roles: int | None = None, executives: int = 0
) -> CompanySize:
    """The largest number said ("11-50 employees", "1,000+"). Unsaid, a long
    list of openings or of executives still rules out a small company."""
    numbers = [int(n.replace(",", "")) for n in re.findall(r"\d[\d,]*", text or "")]
    if not numbers:
        if (open_roles or 0) >= _LARGE_OPENINGS or executives >= _LARGE_EXECUTIVES:
            return CompanySize.LARGE
        if (open_roles or 0) >= _MID_OPENINGS or executives >= _MID_EXECUTIVES:
            return CompanySize.MID
        return CompanySize.UNKNOWN
    size = max(numbers)
    if size <= 50:
        return CompanySize.SMALL
    return CompanySize.MID if size <= 500 else CompanySize.LARGE


def role_category(title: str | None) -> PersonRole:
    words = _words(title)
    if {"founder", "cofounder"} & words:
        return (
            PersonRole.co_founder if "co" in words or "cofounder" in words else PersonRole.founder
        )
    if _RECRUITING & words:
        return PersonRole.recruiter
    if _PEOPLE_TEAM & words:
        return PersonRole.hr
    if {"chief", "president", "vice", "vp", "head", "director"} & words or words & set(_ACRONYMS):
        return PersonRole.executive
    return PersonRole.employee


def choose(
    *,
    role: str,
    people: list[Person],
    leaders: list[SourcedLeader],
    postings: list[RolePosting],
    size_text: str | None,
    open_roles: int | None = None,
    excluded_names: frozenset[str] = frozenset(),
) -> ContactChoice:
    department_name = department(role)
    posting = posting_for(role, postings)
    reports_to = [
        c.title for c in (posting.contacts if posting else []) if c.relation == "reports_to"
    ]
    candidates = _candidates(people, leaders, posting, excluded_names)
    executives = sum(1 for person, _ in candidates if _is_executive(person.title))
    size = company_size(size_text, open_roles, executives)

    scored: list[tuple[int, int, ContactPick]] = []
    for order, (person, named_reason) in enumerate(candidates):
        if named_reason:
            scored.append((_NAMED_BY_POSTING, -order, ContactPick(person, named_reason)))
            continue
        title = next((t for t in reports_to if t and _same_title(t, person.title)), None)
        if title and posting is not None:
            reason = f'The "{posting.title}" posting says the role reports to the {title}.'
            scored.append((_REPORTS_TO_MATCH, -order, ContactPick(person, reason)))
            continue
        rank = _rank(person, department_name)
        weight = _WEIGHT.get(rank, {}).get(size, 0)
        if weight:
            reason = _reason(rank, size, department_name)
            scored.append((weight, -order, ContactPick(person, reason)))
    scored.sort(key=lambda item: (item[0], item[1]), reverse=True)
    search_title = next((t for t in reports_to if t), None) or _usual_contact(size, department_name)
    if scored:
        return ContactChoice(
            picks=[pick for _, _, pick in scored[:MAX_PICKS]], search_title=search_title
        )
    ways_in = _ways_in(candidates, department_name, size)
    return ContactChoice(picks=ways_in, search_title=search_title, fallback=bool(ways_in))


def _ways_in(
    candidates: list[tuple[Person, str | None]], department: str, size: CompanySize
) -> list[ContactPick]:
    """When nobody scores: the founders the site lists, as a way in rather than
    the person deciding. Only founders: anyone else outside the function is no
    use (a CFO cannot route an engineering hire). The function's own people
    come first. ElevenLabs, 2026-11-29: two co-founders found, 109 open roles,
    and the page said nobody looked right."""
    founders = [
        (order, person)
        for order, (person, _) in enumerate(candidates)
        if _rank(person, department) is _Rank.FOUNDER
    ]
    founders.sort(key=lambda item: (not _in_department(_words(item[1].title), department), item[0]))
    at = _AT[size]
    return [
        ContactPick(
            person,
            f"Founder or CEO {at}: unlikely to run this hire, but the most senior person "
            "listed. A way in, not the hiring owner.",
        )
        for _, person in founders[:MAX_PICKS]
    ]


def _candidates(
    people: list[Person],
    leaders: list[SourcedLeader],
    posting: RolePosting | None,
    excluded_names: frozenset[str],
) -> list[tuple[Person, str | None]]:
    """The company's people, its leaders not already listed, and anyone the
    posting names, each once. Board members and advisors are never picked."""
    seen = {name.strip().lower() for name in excluded_names}
    found: list[tuple[Person, str | None]] = []
    for contact in posting.contacts if posting else []:
        if contact.name and contact.name.lower() not in seen:
            seen.add(contact.name.lower())
            relation = (
                "says the role reports to them"
                if contact.relation == "reports_to"
                else "names them as the contact for it"
            )
            person = Person(
                name=contact.name,
                role_category=role_category(contact.title),
                title=contact.title,
                email=contact.email,
                source="job-posting",
            )
            found.append((person, f'The "{posting.title}" posting {relation}.'))
    for person in people:
        if person.name.lower() not in seen:
            seen.add(person.name.lower())
            found.append((person, None))
    for leader in leaders:
        if leader.name.lower() not in seen:
            seen.add(leader.name.lower())
            person = Person(
                name=leader.name,
                role_category=role_category(leader.title),
                title=leader.title,
                source="company-site",
            )
            found.append((person, None))
    return found


def posting_for(role: str, postings: list[RolePosting]) -> RolePosting | None:
    """The posting with this exact title, else the one sharing most of its words."""
    wanted = role.strip().lower()
    exact = next((p for p in postings if p.title.strip().lower() == wanted), None)
    if exact is not None:
        return exact
    role_words = _words(role) - _FILLER
    best, best_overlap = None, 0.0
    for posting in postings:
        if role_words:
            overlap = len(_words(posting.title) & role_words) / len(role_words)
            if overlap > best_overlap:
                best, best_overlap = posting, overlap
    return best if best_overlap >= 0.5 else None


def department(role: str) -> str:
    """The team that hires for this title; "general" when the title says nothing
    known. It used to be engineering, so an accountant was sent to an engineer."""
    families = sorted(role_families(role))
    for family in families:
        if family in _FAMILY_DEPARTMENT:
            return _FAMILY_DEPARTMENT[family]
    field = career_fields.detect([role])
    if field is not None and field.key in _FIELD_DEPARTMENT:
        return _FIELD_DEPARTMENT[field.key]
    technical = families or _words(role) & _DEPARTMENT_WORDS["engineering"]
    return "engineering" if technical else "general"


def _rank(person: Person, department: str) -> _Rank:
    words = _words(person.title)
    if "ceo" in words or {"chief", "executive"} <= words or {"managing", "director"} <= words:
        return _Rank.FOUNDER
    founder = person.role_category in (PersonRole.founder, PersonRole.co_founder) or bool(
        {"founder", "cofounder"} & words
    )
    # "Co-founder, CTO" runs the function: weigh them as its chief, not as a founder.
    if founder and words & {"cto", "cdo", "cpo", "chief"} and _in_department(words, department):
        return _Rank.CHIEF
    if founder:
        return _Rank.FOUNDER
    if person.role_category is PersonRole.recruiter or _RECRUITING & words:
        return _Rank.RECRUITER
    if person.role_category is PersonRole.hr or _PEOPLE_TEAM & words:
        return _Rank.PEOPLE
    if not _in_department(words, department):
        return _Rank.OTHER
    if "chief" in words or words & {"cto", "cdo", "cpo", "cfo", "cmo", "coo"}:
        return _Rank.CHIEF
    if words & {"head", "vp", "vice", "director"}:
        return _Rank.HEAD
    if words & {"manager", "lead", "controller", "matron"}:
        return _Rank.MANAGER
    return _Rank.OTHER


def in_department(title: str | None, department: str) -> bool:
    return _in_department(_words(title), department)


def _in_department(words: set[str], department: str) -> bool:
    accepted = _DEPARTMENT_WORDS[department]
    # Engineering leaders run data teams at most companies, and the reverse.
    if department in ("engineering", "data"):
        accepted = _DEPARTMENT_WORDS["engineering"] | _DEPARTMENT_WORDS["data"]
    return bool(words & accepted)


_AT = {
    CompanySize.SMALL: "at a small company",
    CompanySize.MID: "at a mid-size company",
    CompanySize.LARGE: "at a large company",
    CompanySize.UNKNOWN: "here",
}


def _reason(rank: _Rank, size: CompanySize, department: str) -> str:
    at = _AT[size]
    return {
        _Rank.FOUNDER: f"Founder or CEO {at}, usually the one deciding on hires.",
        _Rank.CHIEF: f"Runs {department} {at}, usually involved in {department} hires.",
        _Rank.HEAD: f"Leads {department} {at}, likely the hiring manager.",
        _Rank.MANAGER: f"Manages the {department} team {at}, likely close to this hire.",
        _Rank.RECRUITER: f"Recruiter {at}, handles hiring for roles like this.",
        _Rank.PEOPLE: f"People team {at}, can point you to the right person.",
    }[rank]


def _is_executive(title: str | None) -> bool:
    words = _words(title)
    return bool(words & {"chief", "president", "vp", "ceo", "cto", "coo", "cfo", "cro", "cpo"})


def _usual_contact(size: CompanySize, department: str) -> str:
    lead = {
        "engineering": "Engineering Manager",
        "data": "Head of Data",
        "design": "Head of Design",
        "product": "Head of Product",
        "sales": "Head of Sales",
        "support": "Head of Customer Success",
        "finance": "Finance Manager",
        "marketing": "Head of Marketing",
        "legal": "General Counsel",
        "operations": "Operations Manager",
        "healthcare": "Clinical Manager",
        "education": "Head of School",
        "people": "Head of People",
        "general": "Recruiter",
    }[department]
    if size is CompanySize.SMALL:
        return "Founder"
    if size is CompanySize.LARGE:
        return "Technical Recruiter" if department in ("engineering", "data") else "Recruiter"
    return lead


def _same_title(reports_to: str, title: str | None) -> bool:
    """ "CTO" is "Chief Technology Officer"; "Head of Data" is "Head of Data &
    Analytics". Every word of the posting's title must be in the person's."""
    wanted = _expanded(reports_to) - _FILLER
    return bool(wanted) and wanted <= _expanded(title)


def _expanded(title: str | None) -> set[str]:
    words = _words(title)
    for short, long in _ACRONYMS.items():
        if short in words:
            words |= set(long.split())
        if set(long.split()) <= words:
            words.add(short)
    return words


def _words(text: str | None) -> set[str]:
    return set(_WORD.findall((text or "").lower().replace("co-founder", "cofounder")))
