"""Whether a proven posting fits this person: where they can work, their
seniority, and their role. Personal, so it lives here and never in sourcing.
Pure: the profile snapshot and sourcing's posting facts in, a verdict with a
one-line reason out.

Location, per work preference (matching v2 design, section 4):
- onsite / hybrid: the posting is in the person's country;
- remote: a remote posting open to the person's country - it names that
  country, or a region or "worldwide" that includes it. A remote posting
  that names only other countries, or no place at all, does not fit;
- in every case: a posting whose countries are all ones the person left out
  (excluded_places) never fits, onsite, relocation or remote alike;
- relocation: a posting in one of the person's chosen regions (anywhere
  when none is chosen) with a stated visa or relocation offer: the
  posting's own, else the company's (its other postings, Hacker News hiring
  posts, careers page). A posting that says no outweighs the company. The UK
  register of licensed sponsors is a label in the reason, never an offer."""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import UTC, datetime

from app.pipelines.state import ProfileSnapshot
from app.schemas.sourcing import SourcingCompanyEvidence, SourcingDiscoveredPosting
from app.utils.countries import country_code, country_name
from app.utils.skills import skill_key


def _codes(codes: str) -> frozenset[str]:
    return frozenset(codes.split())


_EUROPE = _codes(
    "AL AD AT BY BE BA BG HR CY CZ DK EE FI FR DE GR HU IS IE IT LV LI LT LU MT MD MC ME NL "
    "MK NO PL PT RO SM RS SK SI ES SE CH UA GB VA XK"
)
_MIDDLE_EAST = _codes("AE SA QA KW BH OM JO LB IL IQ IR SY YE PS EG TR")
_AFRICA = _codes(
    "DZ AO BJ BW BF BI CV CM CF TD KM CG CD CI DJ EG GQ ER SZ ET GA GM GH GN GW KE LS LR LY "
    "MG MW ML MR MU MA MZ NA NE NG RW ST SN SC SL SO ZA SS SD TZ TG TN UG ZM ZW"
)
_APAC = _codes(
    "PK IN BD LK NP BT MV AF CN HK MO TW JP KR KP MN SG MY ID PH VN TH KH LA MM BN TL AU NZ PG FJ"
)
_LATAM = _codes("MX GT BZ HN SV NI CR PA CU DO HT JM PR CO VE EC PE BO PY UY AR CL BR")
_NORTH_AMERICA = frozenset({"US", "CA"})
_GULF = _codes("SA AE QA KW BH OM")
# Onboarding's region codes (models/profile.REGION_VALUES); None is anywhere.
REGION_COUNTRIES: dict[str, frozenset[str] | None] = {
    "pakistan": frozenset({"PK"}),
    "middle_east": _MIDDLE_EAST,
    "gulf_saudi": _GULF,
    "uae": frozenset({"AE"}),
    "europe": _EUROPE,
    "uk": frozenset({"GB"}),
    "us": frozenset({"US"}),
    "canada": frozenset({"CA"}),
    "worldwide": None,
}
# Regions a person can leave out (models/profile.EXCLUDED_REGION_VALUES).
EXCLUDED_REGION_COUNTRIES: dict[str, frozenset[str]] = {
    "europe": _EUROPE,
    "middle_east": _MIDDLE_EAST,
    "africa": _AFRICA,
    "asia_pacific": _APAC,
    "latin_america": _LATAM,
    "north_america": _NORTH_AMERICA,
}
_EVERYWHERE = re.compile(r"\b(worldwide|anywhere|global|globally|international)\b", re.I)
_REGIONS: tuple[tuple[re.Pattern[str], frozenset[str]], ...] = (
    (re.compile(r"\bemea\b", re.I), _EUROPE | _MIDDLE_EAST | _AFRICA),
    (re.compile(r"\b(europe|european union|eu)\b", re.I), _EUROPE),
    (re.compile(r"\b(middle east|mena|gcc|gulf)\b", re.I), _MIDDLE_EAST),
    (re.compile(r"\b(apac|asia[- ]pacific|asia|south asia)\b", re.I), _APAC),
    (re.compile(r"\b(latam|latin america|south america)\b", re.I), _LATAM),
    (re.compile(r"\b(north america|americas)\b", re.I), _NORTH_AMERICA | _LATAM),
)
_REMOTE = re.compile(r"\bremote\b|home[- ]based|work from home|\bwfh\b|distributed", re.I)

_JUNIOR = re.compile(r"\b(junior|jr\.?|intern|internship|graduate|entry[- ]level|trainee)\b", re.I)
_SENIOR = re.compile(r"\b(senior|sr\.?|lead)\b", re.I)
_STAFF = re.compile(r"\b(staff|principal|head of|director|vp|vice president|chief)\b", re.I)
_DATE = re.compile(
    r"(?:(?P<name>[a-z]{3,9})\.?,?\s*|(?P<number>\d{1,2})\s*[/.-]\s*)?"
    r"(?:(?P<year>(?:19|20)\d\d)|['\u2019](?P<short>\d\d))\b",
    re.I,
)
_MONTHS = {
    name: number
    for number, name in enumerate(
        ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"), 1
    )
}
# Training roles count at this share of a month: a fellowship is not a job.
_TRAINING = re.compile(r"\b(intern|internship|fellow|fellowship|trainee|apprentice)\b", re.I)
_TRAINING_WEIGHT = 0.5
_GRADUATE_WINDOW_YEARS = 2
_STATED_YEARS = re.compile(r"\b(\d{1,2})(?:\.\d)?\+?\s*(?:years?|yrs?)\b", re.I)
_PRESENT = re.compile(r"\b(present|current|now|today)\b", re.I)

# Role families. A posting whose family the person does not target is a
# different job, however many words it shares ("Mobile Device RE / Software
# Engineer" is not a full-stack role).
_FAMILIES: dict[str, re.Pattern[str]] = {
    "frontend": re.compile(r"front[- ]?end|\breact\b|\bui engineer\b|\bweb developer\b", re.I),
    "backend": re.compile(r"back[- ]?end|\bserver[- ]side\b|\bapi engineer\b", re.I),
    "fullstack": re.compile(r"full[- ]?stack", re.I),
    "mobile": re.compile(r"\bmobile\b|\bios\b|\bandroid\b|\bflutter\b|react native", re.I),
    "data_analysis": re.compile(
        r"\bdata analyst|\banalytics\b|business intelligence|\bbi\b|product analyst", re.I
    ),
    "data_engineering": re.compile(r"data engineer|analytics engineer|\betl\b", re.I),
    "ml": re.compile(
        r"machine learning|\bml\b|mlops|\bai engineer|data scientist|deep learning|\bnlp\b", re.I
    ),
    "devops": re.compile(
        r"devops|\bsre\b|site reliability|platform engineer|infrastructure|cloud engineer", re.I
    ),
    "qa": re.compile(r"\bqa\b|quality assurance|test engineer|\bsdet\b|automation tester", re.I),
    "security": re.compile(r"security|penetration|\bsoc\b", re.I),
    "embedded": re.compile(r"embedded|firmware|hardware|\bfpga\b", re.I),
    "design": re.compile(r"designer|\bux\b|ui/ux", re.I),
    "product": re.compile(r"product manager|product owner", re.I),
    "sales": re.compile(r"\bsales\b|account executive|business development", re.I),
    # Pre-sales, not software engineering: "Solutions Engineer" shares only
    # "engineer" with a developer's targets (linear.app, 2026-11-05).
    "sales_engineering": re.compile(
        r"\bsolutions? (engineer|architect|consultant)|\bsales engineer|pre-?sales", re.I
    ),
    # "Technical Support Engineer" shares a word with engineering roles and
    # is not one (2026-10-31 marks: Samsara, TaptapSend).
    "support": re.compile(
        r"\bsupport (engineer|specialist|analyst|agent)|technical support|it support|"
        r"customer (support|success)|help ?desk|service desk",
        re.I,
    ),
}
# Languages and frameworks a title can name. A title that names some, none
# of which the person lists, is a different stack ("PHP Developer" for a
# Python profile, 2026-10-31 marks).
_STACK = re.compile(
    r"(?<![\w.+#])(php|laravel|java|kotlin|scala|\.net|c#|ruby|rails|golang|go|python|"
    r"django|node\.?js|react|angular|vue|swift|flutter|salesforce|sap|wordpress|magento|"
    r"c\+\+|rust|elixir)(?![\w+#])",
    re.I,
)
_COMPATIBLE = {
    "fullstack": {"frontend", "backend"},
    "frontend": {"fullstack"},
    "backend": {"fullstack"},
}
# Families that a plain "Software Engineer" title can mean.
_GENERIC_SOFTWARE = {"frontend", "backend", "fullstack", "data_engineering", "devops"}
# What a generic "Software Engineer / Developer" target takes: product
# engineering, not platform, DevOps or data work (2026-10-31 marks: Samsara;
# 2026-11-02: 26 of Supabase's 68 roles "fit" a backend profile).
_GENERIC_TARGET_TAKES = {"frontend", "backend", "fullstack"}
_MANAGES = re.compile(
    r"\b(engineering|software|development|data|design|team)\s+manager\b|\bmanager,", re.I
)
_HEADS = re.compile(
    r"\b(engineer|developer|analyst|scientist|designer|manager|architect|programmer)\b", re.I
)


# Below this, a posting's named skills are too thin to rule it out.
_MIN_NAMED_SKILLS = 3


@dataclass(frozen=True)
class Fit:
    ok: bool
    reason: str


def fit(
    profile: ProfileSnapshot,
    posting: SourcingDiscoveredPosting,
    company: SourcingCompanyEvidence | None = None,
) -> Fit:
    """The location verdict carries the reason shown for a match."""
    where = location_fit(profile, posting, company)
    if not where.ok:
        return where
    for check in (seniority_fit, role_fit, skills_fit):
        verdict = check(profile, posting)
        if not verdict.ok:
            return verdict
    return where


def location_fit(
    profile: ProfileSnapshot,
    posting: SourcingDiscoveredPosting,
    company: SourcingCompanyEvidence | None = None,
) -> Fit:
    home = country_code(profile.location or "")
    preferences = {p.lower() for p in profile.work_preference}
    countries = _posting_countries(posting)
    place = ", ".join(posting.locations) or country_name(posting.country or "") or "not stated"
    remote = posting.workplace_type == "remote" or any(
        _REMOTE.search(location) for location in posting.locations
    )
    excluded = excluded_countries(profile.excluded_places)
    if countries and countries <= excluded:
        return Fit(False, f"{place} is a place you left out")
    in_home = bool(home) and home in countries
    if preferences & {"onsite", "hybrid"} and in_home and posting.workplace_type != "remote":
        return Fit(True, f"{_mode(posting)} in {place}")
    if "remote" in preferences and remote and home and _open_to(posting, countries, home):
        return Fit(True, f"Remote, open to {country_name(home)} ({place})")
    offer = _relocation_offer(posting, company)
    if "relocation" in preferences and offer and _in_regions(countries, profile.regions):
        label = "; UK licensed sponsor" if company and company.uk_licensed_sponsor else ""
        return Fit(True, f"{place}, with {offer}{label}")
    return Fit(False, f"location {place} does not fit {', '.join(sorted(preferences)) or 'any'}")


def skills_fit(profile: ProfileSnapshot, posting: SourcingDiscoveredPosting) -> Fit:
    """A posting that names several technologies, none of them the person's,
    is a different job whatever its title. Too few named, or no skills on the
    profile, says nothing."""
    named = {skill_key(skill) for skill in posting.skills}
    own = {skill_key(skill) for skill in profile.skills}
    if len(named) >= _MIN_NAMED_SKILLS and own and not named & own:
        return Fit(False, "none of the skills it asks for")
    return Fit(True, "")


def seniority_fit(profile: ProfileSnapshot, posting: SourcingDiscoveredPosting) -> Fit:
    years = experience_years(profile)
    title = posting.title
    if _STAFF.search(title) and (years is None or years < 7):
        return Fit(False, "staff-level role")
    if _JUNIOR.search(title) and years is not None and years >= 3:
        return Fit(False, "junior role")
    if _SENIOR.search(title) and years is not None and years < 3:
        return Fit(False, "senior role")
    return Fit(True, "")


def role_fit(profile: ProfileSnapshot, posting: SourcingDiscoveredPosting) -> Fit:
    # Managing people is a different job from doing the work ("Senior
    # Engineering Manager, Grafana Frontend" for a Frontend Engineer, 2026-11-14).
    if _MANAGES.search(posting.title) and not any(
        _MANAGES.search(role) for role in profile.target_roles
    ):
        return Fit(False, "management role")
    stack = {match.lower() for match in _STACK.findall(posting.title)}
    known = " ".join(profile.skills).lower()
    if stack and not any(re.search(rf"(?<![\w+#.]){re.escape(s)}(?![\w+#])", known) for s in stack):
        return Fit(False, "different stack")
    title_families = _families(posting.title)
    target_families: set[str] = set()
    generic_target = False
    for role in profile.target_roles:
        families = _families(role)
        target_families |= families
        generic_target = generic_target or (not families and bool(_HEADS.search(role)))
    allowed = set(target_families)
    for family in target_families:
        allowed |= _COMPATIBLE.get(family, set())
    if generic_target:
        allowed |= _GENERIC_TARGET_TAKES
    if title_families:
        if title_families & allowed:
            return Fit(True, "")
        return Fit(False, f"{', '.join(sorted(title_families))} role")
    # A title with no specialty ("Software Engineer") fits a generic or a
    # general software target, not a specialist one (machine learning, data).
    if not (generic_target or target_families & _GENERIC_SOFTWARE):
        return Fit(False, "generic role for a specialist target")
    title_heads = {h.lower() for h in _HEADS.findall(posting.title)}
    target_heads = {h.lower() for role in profile.target_roles for h in _HEADS.findall(role)}
    if title_heads & target_heads:
        return Fit(True, "")
    return Fit(False, "different role")


def experience_years(profile: ProfileSnapshot, *, now: datetime | None = None) -> float | None:
    """Months actually worked, in years to one decimal: jobs that overlap
    count once, gaps between jobs not at all, and internships and fellowships
    at half. Without a dated job, what the summary says ("3 years of
    experience"); a summary goes stale, dated jobs do not."""
    today = now or datetime.now(UTC)
    worked: dict[int, float] = {}
    for entry in profile.work_history:
        start = _month(entry.get("start_date"), today=today, end=False)
        end = _month(entry.get("end_date"), today=today, end=True)
        if start is None or end is None or end < start:
            continue
        weight = _TRAINING_WEIGHT if _TRAINING.search(str(entry.get("title") or "")) else 1.0
        for month in range(start, end + 1):
            worked[month] = max(worked.get(month, 0.0), weight)
    if worked:
        return round(sum(worked.values()) / 12, 1)
    stated = _STATED_YEARS.search(profile.summary or "")
    if stated:
        return float(stated.group(1))
    return _years_since_graduating(profile, today)


def _years_since_graduating(profile: ProfileSnapshot, today: datetime) -> float | None:
    """A recent graduate with no dated job is early in their career, not unknown:
    without this a fresh graduate is offered senior roles. An older degree says
    nothing about experience, so only the last two years count."""
    now = today.year * 12 + today.month - 1
    ends = [
        _month(entry.get("end_date"), today=today, end=True)
        for entry in profile.education
        if str(entry.get("end_date") or "").strip()
    ]
    since = [(now - end) / 12 for end in ends if end is not None]
    if not since or min(since) > _GRADUATE_WINDOW_YEARS:
        return None
    return round(max(0.0, min(since)), 1)


def _month(value: object, *, today: datetime, end: bool) -> int | None:
    """A resume date as a month count ("Sep '25", "Sep 2025", "09/2025",
    "2025", "Present"). A bare year starts in January and ends in December;
    a missing end date means the job is current."""
    text = str(value or "").strip()
    if end and (not text or _PRESENT.search(text)):
        return today.year * 12 + today.month - 1
    found = _DATE.search(text)
    if not found:
        return None
    year = int(found["year"]) if found["year"] else 2000 + int(found["short"])
    if found["name"]:
        month = _MONTHS.get(found["name"][:3].lower())
    elif found["number"]:
        month = int(found["number"])
    else:
        month = 12 if end else 1
    if not month or not 1 <= month <= 12:
        month = 12 if end else 1
    return year * 12 + month - 1


def excluded_countries(places: list[str]) -> frozenset[str]:
    """ISO codes for the countries and regions a person left out."""
    codes: set[str] = set()
    for place in places:
        codes |= EXCLUDED_REGION_COUNTRIES.get(place, {place.upper()})
    return frozenset(codes)


def role_families(text: str) -> set[str]:
    """Role families a title or target role names (frontend, data_analysis...)."""
    return _families(text)


def primary_family(text: str) -> str | None:
    """The first family a title names, in _FAMILIES order: one per role, so
    a rating teaches one thing."""
    return next((name for name, pattern in _FAMILIES.items() if pattern.search(text)), None)


def level(title: str) -> str:
    """junior, mid, senior or staff, by the same words seniority_fit reads."""
    if _STAFF.search(title):
        return "staff"
    if _SENIOR.search(title):
        return "senior"
    if _JUNIOR.search(title):
        return "junior"
    return "mid"


def _families(text: str) -> set[str]:
    return {name for name, pattern in _FAMILIES.items() if pattern.search(text)}


# One location field can list several places: "Germany - Berlin; London,
# England, United Kingdom; Spain - Madrid" is three, not Spain.
_PLACES = re.compile(r"\s*(?:;|\||•|\s/\s)\s*")


def _posting_countries(posting: SourcingDiscoveredPosting) -> set[str]:
    places = [place for location in posting.locations for place in _PLACES.split(location)]
    codes = {code for code in map(country_code, places) if code}
    if posting.country:
        codes.add(posting.country.upper())
    return codes


def _open_to(posting: SourcingDiscoveredPosting, countries: set[str], home: str) -> bool:
    if home in countries:
        return True
    text = " ".join(posting.locations)
    if _EVERYWHERE.search(text):
        return True
    return any(pattern.search(text) and home in members for pattern, members in _REGIONS)


def _relocation_offer(
    posting: SourcingDiscoveredPosting, company: SourcingCompanyEvidence | None
) -> str | None:
    """Moving countries needs a visa: an explicit "no visa sponsorship", the
    posting's or the company's, outweighs any relocation help."""
    if posting.visa_sponsorship == "offered":
        return "visa sponsorship"
    if posting.visa_sponsorship == "not_offered":
        return None
    company_visa = company.visa_sponsorship if company else "not_stated"
    if company_visa == "not_offered":
        return None
    if posting.relocation_support == "offered":
        return "relocation support"
    if company_visa == "offered":
        return "visa sponsorship (company)"
    if company and company.relocation_support == "offered":
        return "relocation support (company)"
    return None


def _in_regions(countries: set[str], regions: list[str]) -> bool:
    allowed: set[str] = set()
    for region in regions:
        members = REGION_COUNTRIES.get(region)
        if members is None:
            return True
        allowed |= members
    return not regions or bool(countries & allowed)


def _mode(posting: SourcingDiscoveredPosting) -> str:
    return {"hybrid": "Hybrid", "onsite": "Onsite"}.get(posting.workplace_type or "", "Based")
