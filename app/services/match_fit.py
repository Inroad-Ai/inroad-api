"""Whether a proven posting fits this person: where they can work, their
seniority, and their role. Personal, so it lives here and never in sourcing.
Pure: the profile snapshot and sourcing's posting facts in, a verdict with a
one-line reason out.

Location, per work preference (matching v2 design, section 4). An unknown
country passes remote postings with a reason that asks for it; an unknown
preference with a known country counts as remote or in that country:
- onsite / hybrid: the posting is in the person's country, and not in another
  big city of it (Manchester does not take London). A smaller town may be next
  door, so it is kept and ranked last (match_facts);
- remote: a remote posting open to the person's country - it names that
  country, or a region or "worldwide" that includes it, in its location or
  as "remote worldwide" in its title. A remote posting that names only other
  countries, or no place at all, does not fit;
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
from app.services import career_fields
from app.utils.countries import country_code, country_name, is_hub_city, one_commute
from app.utils.places import city_of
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
OTHER_CITY = "in another city"
_OFFICE = re.compile(r"\s+(?:office|hq|headquarters)\b", re.I)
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
# In a title the word needs "remote" beside it and nothing after it: "100%
# Remote Worldwide" and "[Remote / Global]" say where the job is open, "Remote
# Global Payments Engineer" does not.
_REMOTE_EVERYWHERE = re.compile(
    r"\bremote\W{1,4}(?:from\s+)?(?:worldwide|anywhere|global|globally|international)"
    r"\s*(?:$|[^\w\s])",
    re.I,
)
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
_SENIOR = re.compile(r"\b(senior|sr\.?|snr\.?|lead(?!\s+gen))\b", re.I)
_TEAM_LEADER = re.compile(r"\bteam\s+(?:leader|manager)\b", re.I)
# The ordinary grade for most people, and out of reach only for someone starting out.
_EXPERIENCED = re.compile(r"\bexperienced\b", re.I)
# A staff nurse or staff accountant is the ordinary qualified grade, not a
# level above senior as in "Staff Engineer".
_STAFF = re.compile(
    r"\b(staff(?!\s+(?:nurse|midwife|accountant|pharmacist|physician|physiotherapist|therapist|"
    r"radiographer|teacher)\b)|principal|head of|director|vp|vice president|chief)\b",
    re.I,
)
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
        r"machine[- ]learning|\bml\b|mlops|data scientist|deep[- ]learning|\bnlp\b|"
        r"computer vision|\bperception\b|applied scientist|\bllm engineer|"
        r"\bai (?:(?!qa|product|sales|support|test|solutions|content|automation)\w+ )?"
        r"(?:engineer(?!ing manager)|developer|scientist|researcher)",
        re.I,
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
    r"\b(engineering|software|development|data|design|team|analytics|analysis|insights?|"
    r"intelligence|bi|reporting)\s+manager\b|\bmanager,|"
    r"\bmanager\s+of\s+(?:data|analytics|engineering|software|development|design|insights?)\b",
    re.I,
)
# Runs the people who do the job, so it holds every word of the job's own title.
_MANAGES_THEM = re.compile(
    r"\b(analysts?|engineers?|developers?|designers?|scientists?)\s+manager\b", re.I
)
# A job of its own, not a step up: "Product Manager, Payments" is what a product manager wants.
_MANAGER_JOBS = re.compile(r"\b(product|qa)\s+manager\b", re.I)
_HEADS = re.compile(
    r"\b(engineer|developer|analyst|scientist|designer|manager|architect|programmer)\b", re.I
)


# Targets outside the families above (nurse, accountant, teacher, civil
# engineer) match on the words of the title instead. "Engineer" alone reads
# as software unless another discipline qualifies it.
_SOFTWARE_WORDS = re.compile(r"\b(software|developer|programmer|engineer|engineering|swe)\b", re.I)
_OTHER_ENGINEERING = re.compile(
    r"\b(civil|mechanical|electrical|chemical|structural|process|manufacturing|biomedical|"
    r"petroleum|environmental|industrial|aerospace|automotive|marine|mining|geotechnical|"
    r"sound|audio|maintenance|field service|quality control)\b",
    re.I,
)
# Words that grade or qualify a role without changing what the job is.
_MODIFIERS = frozenset(
    {
        "senior",
        "sr",
        "junior",
        "jr",
        "lead",
        "principal",
        "staff",
        "head",
        "chief",
        "associate",
        "assistant",
        "registered",
        "certified",
        "licensed",
        "general",
        "entry",
        "level",
        "mid",
        "i",
        "ii",
        "iii",
        "iv",
        "of",
        "and",
        "the",
        "a",
        "an",
        "to",
        "for",
        "in",
        "at",
        "with",
        "remote",
        "hybrid",
        "onsite",
        "full",
        "time",
        "part",
        "contract",
        "temporary",
    }
)
_WORD = re.compile(r"[a-z][a-z+#&.]*", re.I)


# "Primary Teacher" and "Primary School Teacher" are one job.
_SCHOOL_STAGE = re.compile(r"\b(primary|secondary|elementary|middle|nursery)\s+school\b", re.I)


def _content_words(text: str) -> set[str]:
    text = _SCHOOL_STAGE.sub(r"\1", text)
    return {w.lower().rstrip("s") for w in _WORD.findall(text)} - _MODIFIERS


_SOFTWARE_FIELDS = frozenset({"software", "data"})


def _field_key(text: str) -> str | None:
    field = career_fields.detect([text])
    return field.key if field else None


def _generic_software(role: str) -> bool:
    """ "Engineer" alone reads as software; "Site Engineer" or "HVAC
    Engineer" name another field and match on their own words."""
    if not _SOFTWARE_WORDS.search(role) or _OTHER_ENGINEERING.search(role):
        return False
    return _field_key(role) in (None, *_SOFTWARE_FIELDS)


def _family_target(role: str) -> bool:
    return bool(_families(role)) or _generic_software(role)


def _words_match(role: str, title: str) -> bool:
    """Every word of the target in the title, and the title not naming a
    different field: "Architect" does not take "Software Architect", nor
    "Nurse" a "Nurse Recruiter"."""
    wanted = _content_words(role)
    if not wanted or not wanted <= _content_words(title):
        return False
    target, posting = _field_key(role), _field_key(title)
    return target is None or posting is None or target == posting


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
    place = _place_named(posting)
    remote = posting.workplace_type == "remote" or any(
        _REMOTE.search(location) for location in posting.locations
    )
    excluded = excluded_countries(profile.excluded_places)
    if countries and countries <= excluded:
        return Fit(False, f"{place} is a place you left out")
    # What the person has not told us yet is unknown, not "no": a first scan
    # right after onboarding still shows remote openings, saying what to add.
    if not home and remote and (not preferences or "remote" in preferences):
        return Fit(True, f"Remote ({place}). Add your country to confirm it is open to you")
    if not preferences and home:
        preferences = {"remote", "onsite", "hybrid"}
    in_home = bool(home) and home in countries
    in_person = bool(preferences & {"onsite", "hybrid"}) and posting.workplace_type != "remote"
    other_city = "relocation" not in preferences and in_another_city(
        profile.location, posting.locations
    )
    if in_person and in_home and not other_city:
        return Fit(True, f"{_mode(posting)} in {place}")
    if "remote" in preferences and remote and home and _open_to(posting, countries, home):
        return Fit(True, f"Remote, open to {country_name(home)} ({place})")
    offer = _relocation_offer(posting, company)
    if "relocation" in preferences and offer and _in_regions(countries, profile.regions):
        label = "; UK licensed sponsor" if company and company.uk_licensed_sponsor else ""
        return Fit(True, f"{place}, with {offer}{label}")
    if in_person and in_home:
        return Fit(False, OTHER_CITY)
    return Fit(False, f"location {place} does not fit {', '.join(sorted(preferences)) or 'any'}")


def open_worldwide(posting: SourcingDiscoveredPosting) -> bool:
    """Said outright, by the title ("100% Remote Worldwide") or as one of its places.
    The city a board files it under is then not where the job is."""
    places = (_REMOTE.sub(" ", place).strip(" ()-\u2013\u2014,/") for place in posting.locations)
    return bool(_REMOTE_EVERYWHERE.search(posting.title)) or any(
        _EVERYWHERE.fullmatch(place) for place in places
    )


def names_a_region(text: str) -> bool:
    """ "EMEA", "Worldwide" or "Home based": wider than any one city."""
    return bool(_EVERYWHERE.search(text) or _REMOTE.search(text)) or any(
        pattern.search(text) for pattern, _ in _REGIONS
    )


def in_another_city(home: str | None, locations: list[str]) -> bool:
    """Every place it names is another big city than the person's own. Both must be
    cities we know: a smaller town may be next door, and is never ruled out here."""
    own = city_of(home)
    if own is None or not is_hub_city(own):
        return False
    text = " ".join(locations)
    if re.search(rf"\b{re.escape(own)}\b", text, re.I):
        return False
    cities = [city_of(_OFFICE.sub("", location)) for location in locations]
    return bool(cities) and all(
        city is not None and is_hub_city(city) and not one_commute(own, city) for city in cities
    )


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
    starting = _wants_junior(profile) if years is None else years < 2
    if _SENIOR.search(title) and (starting or (years is not None and years < 3)):
        return Fit(False, "senior role")
    if _EXPERIENCED.search(title) and starting:
        return Fit(False, "senior role")
    asked = any(map(_TEAM_LEADER.search, profile.target_roles))
    if _TEAM_LEADER.search(title) and starting and not asked:
        return Fit(False, "senior role")
    return Fit(True, "")


def _wants_junior(profile: ProfileSnapshot) -> bool:
    """Every role they target is a junior one: what their level is when nothing
    on the profile dates their experience."""
    return bool(profile.target_roles) and all(map(_JUNIOR.search, profile.target_roles))


def role_fit(profile: ProfileSnapshot, posting: SourcingDiscoveredPosting) -> Fit:
    asked_to_manage = any(re.search(r"\bmanager\b", role, re.I) for role in profile.target_roles)
    if _MANAGES_THEM.search(posting.title) and not asked_to_manage:
        return Fit(False, "management role")
    # Targets outside software are matched on their words first: the
    # management and stack rules below read software titles ("Store Manager,
    # Lahore" is not a management step, nor "Go-To-Market" a Go stack).
    others = [role for role in profile.target_roles if not _family_target(role)]
    if any(_words_match(role, posting.title) for role in others):
        return Fit(True, "")
    # Managing people is a different job from doing the work ("Senior
    # Engineering Manager, Grafana Frontend" for a Frontend Engineer, 2026-11-14).
    if (
        _MANAGES.search(posting.title)
        and not any(_MANAGES.search(role) for role in profile.target_roles)
        and not _manager_jobs(posting.title) & _manager_jobs(*profile.target_roles)
    ):
        return Fit(False, "management role")
    stack = {match.lower() for match in _STACK.findall(posting.title)}
    known = " ".join(profile.skills).lower()
    if stack and not any(re.search(rf"(?<![\w+#.]){re.escape(s)}(?![\w+#])", known) for s in stack):
        return Fit(False, "different stack")
    family_roles = [role for role in profile.target_roles if _family_target(role)]
    if not family_roles:
        return Fit(False, "different role")
    title_families = _families(posting.title)
    target_families: set[str] = set()
    generic_target = False
    for role in family_roles:
        families = _families(role)
        target_families |= families
        generic_target = generic_target or (not families and _generic_software(role))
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
    # "Site Engineer" shares the head word with a software target.
    if _field_key(posting.title) not in (None, *_SOFTWARE_FIELDS):
        return Fit(False, "different field")
    title_heads = {h.lower() for h in _HEADS.findall(posting.title)}
    target_heads = {h.lower() for role in family_roles for h in _HEADS.findall(role)}
    if title_heads & target_heads:
        return Fit(True, "")
    return Fit(False, "different role")


def experience_years(profile: ProfileSnapshot, *, now: datetime | None = None) -> float | None:
    """Months actually worked, in years to one decimal: jobs that overlap
    count once, gaps between jobs not at all, and internships and fellowships
    at half. Without a dated job, the years the person typed, then what the
    summary says ("3 years of experience"); a summary goes stale, dated jobs
    do not."""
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
    if profile.stated_years is not None:
        return round(profile.stated_years + _years_since(profile.stated_years_at, today), 1)
    stated = _STATED_YEARS.search(profile.summary or "")
    if stated:
        return float(stated.group(1))
    return _years_since_graduating(profile, today)


def _years_since(moment: datetime | None, today: datetime) -> float:
    if moment is None:
        return 0.0
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=UTC)
    return max((today - moment).days, 0) / 365.25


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


def _manager_jobs(*titles: str) -> set[str]:
    return {name.lower() for title in titles for name in _MANAGER_JOBS.findall(title)}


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


_PLACES_SHOWN = 3


def _place_named(posting: SourcingDiscoveredPosting) -> str:
    """The posting's place in the reason a person reads. A job open worldwide
    can be filed under twenty cities."""
    if _REMOTE_EVERYWHERE.search(posting.title):
        return "worldwide"
    # Boards leave gaps in a place: "Berlin, , Germany".
    named = [", ".join(p.strip() for p in x.split(",") if p.strip()) for x in posting.locations]
    shown = ", ".join(named[:_PLACES_SHOWN])
    more = len(posting.locations) - _PLACES_SHOWN
    if more > 0:
        return f"{shown} and {more} more"
    return shown or country_name(posting.country or "") or "not stated"


_TITLE_PLACE = re.compile(r"\(([^()]+)\)\s*$")


def _titled_elsewhere(title: str, home: str) -> bool:
    """ "Full Stack Engineer (China)" is for China, whatever wider region its board lists."""
    named = _TITLE_PLACE.search(title)
    if named is None:
        return False
    parts = re.split(r"\s*(?:,|/|&|\bor\b|\band\b)\s*", named.group(1))
    codes = {code for code in map(country_code, parts) if code}
    return bool(codes) and home not in codes


def _open_to(posting: SourcingDiscoveredPosting, countries: set[str], home: str) -> bool:
    if _titled_elsewhere(posting.title, home):
        return False
    if home in countries:
        return True
    text = " ".join(posting.locations)
    if _EVERYWHERE.search(text) or _REMOTE_EVERYWHERE.search(posting.title):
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
