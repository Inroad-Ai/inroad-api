"""Stage B's fit check: where the person can work, their seniority and their
role, against the facts sourcing read from the posting's own board. Cases
are the ones the 2026-10-31 baseline got wrong."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from app.pipelines.state import ProfileSnapshot
from app.schemas.sourcing import SourcingCompanyEvidence, SourcingDiscoveredPosting
from app.services.match_fit import (
    experience_years,
    fit,
    location_fit,
    role_fit,
    seniority_fit,
    skills_fit,
)

PK_REMOTE = ProfileSnapshot(
    target_roles=["Frontend Engineer"],
    work_preference=["remote"],
    location="Karachi, Pakistan",
    work_history=[{"start_date": "Jun 2020", "end_date": "Present"}],
)


def _posting(title="Frontend Engineer", locations=("Remote",), **fields):
    return SourcingDiscoveredPosting(
        title=title, url="https://x/1", locations=list(locations), **fields
    )


@pytest.mark.parametrize(
    ("posting", "ok"),
    [
        # Lever's country says where a "Remote" role may be done.
        (_posting(country="US", workplace_type="remote"), False),
        (_posting(locations=["Wroclaw"], country="PL", workplace_type="remote"), False),
        (_posting(locations=["Remote - Worldwide"], workplace_type="remote"), True),
        (_posting(locations=["Remote (APAC)"], workplace_type="remote"), True),
        (_posting(locations=["Remote, EMEA"], workplace_type="remote"), False),
        (_posting(locations=["Lahore, Pakistan"], workplace_type="remote"), True),
        (_posting(locations=["Remote - Islamabad & Lahore"]), True),
        # Real titles of 2026-12-27 that say it where the location does not.
        (_posting("Frontend Engineer - 100% Remote Worldwide", workplace_type="remote"), True),
        (_posting("Frontend Engineer [Remote / Global]", workplace_type="remote"), True),
        (
            _posting(
                "Frontend Engineer (Remote, International)",
                ["Remote, Spain"],
                country="ES",
                workplace_type="remote",
            ),
            True,
        ),
        (_posting("Remote Global Payments Frontend Engineer", workplace_type="remote"), False),
        (
            _posting("Frontend Engineer (Remote, anywhere in the US)", workplace_type="remote"),
            False,
        ),
        # Remote with no place at all is not "open to Pakistan".
        (_posting(locations=["Remote"]), False),
        (_posting(locations=["Karachi, Pakistan"], workplace_type="onsite"), False),
    ],
)
def test_remote_means_open_to_the_persons_country(posting, ok):
    assert fit(PK_REMOTE, posting).ok is ok


@pytest.mark.parametrize(
    ("posting", "reason"),
    [
        (
            _posting(locations=["Lahore, Pakistan"], workplace_type="remote"),
            "Remote, open to Pakistan (Lahore, Pakistan)",
        ),
        (
            _posting(
                locations=["Spain", "Italy", "Poland", "Pakistan", "Kenya"],
                workplace_type="remote",
            ),
            "Remote, open to Pakistan (Spain, Italy, Poland and 2 more)",
        ),
        (
            _posting("Engineer (100% Remote, Worldwide)", ["Spain"], workplace_type="remote"),
            "Remote, open to Pakistan (worldwide)",
        ),
    ],
)
def test_the_reason_stays_short(posting, reason):
    assert location_fit(PK_REMOTE, posting).reason == reason


def test_onsite_means_the_persons_country_and_not_remote_elsewhere():
    uae = ProfileSnapshot(
        target_roles=["Data Analyst"], work_preference=["onsite"], location="Dubai, UAE"
    )
    hybrid = _posting("Product Analyst", ["Dubai"], country="AE", workplace_type="hybrid")
    assert fit(uae, hybrid).ok and fit(uae, hybrid).reason == "Hybrid in Dubai"
    assert not fit(uae, _posting("Data Analyst", ["London"], country="GB")).ok
    assert not fit(
        uae, _posting("Data Analyst", ["Dubai"], country="AE", workplace_type="remote")
    ).ok


def test_relocation_needs_a_stated_offer():
    moving = ProfileSnapshot(
        target_roles=["Senior DevOps Engineer"],
        work_preference=["relocation"],
        location="Lahore, Pakistan",
        work_history=[{"start_date": "2016", "end_date": "Present"}],
    )
    toronto = dict(title="Senior DevOps Engineer", locations=["Toronto, Canada"], country="CA")
    assert fit(moving, _posting(**toronto, visa_sponsorship="offered")).ok
    assert fit(moving, _posting(**toronto, relocation_support="offered")).ok
    assert not fit(moving, _posting(**toronto)).ok
    assert not fit(moving, _posting(**toronto, visa_sponsorship="not_offered")).ok


def test_relocation_stays_inside_the_chosen_regions():
    moving = ProfileSnapshot(
        target_roles=["Senior DevOps Engineer"],
        work_preference=["relocation"],
        location="Lahore, Pakistan",
        regions=["canada", "uk"],
        work_history=[{"start_date": "2016", "end_date": "Present"}],
    )
    offer = dict(title="Senior DevOps Engineer", relocation_support="offered")
    assert fit(moving, _posting(**offer, locations=["Toronto, Canada"], country="CA")).ok
    assert fit(moving, _posting(**offer, locations=["London"], country="GB")).ok
    # The 2026-10-31 eval matched these while no regions were stored.
    assert not fit(moving, _posting(**offer, locations=["Berlin"], country="DE")).ok
    assert not fit(moving, _posting(**offer, locations=["Durham, NC"], country="US")).ok
    anywhere = moving.model_copy(update={"regions": ["worldwide"]})
    assert fit(anywhere, _posting(**offer, locations=["Berlin"], country="DE")).ok


@pytest.mark.parametrize(
    ("title", "ok"),
    [
        ("Junior Frontend Developer", False),  # 6 years of experience
        ("Staff Frontend Engineer", False),
        ("Senior Frontend Engineer", True),
        ("Frontend Engineer", True),
    ],
)
def test_seniority(title, ok):
    posting = _posting(title, ["Remote - Worldwide"], workplace_type="remote")
    assert fit(PK_REMOTE, posting).ok is ok


@pytest.mark.parametrize(
    ("title", "ok"),
    [
        ("Staff Nurse ICU/HDU", True),
        ("Staff Accountant", True),
        ("Staff Engineer", False),
        ("Staff Nursery Manager", False),
        ("Chief Nurse", False),
        ("Principal Accountant", False),
    ],
)
def test_staff_nurse_is_the_ordinary_grade(title, ok):
    person = ProfileSnapshot(target_roles=["Nurse"], stated_years=4)
    assert seniority_fit(person, _posting(title)).ok is ok


@pytest.mark.parametrize(
    ("roles", "title", "ok"),
    [
        (
            ["Software Engineer", "Full Stack Engineer"],
            "Mobile Device RE / Software Engineer",
            False,
        ),
        (["Software Engineer"], "Senior Backend Engineer", True),
        (["Full Stack Engineer"], "Frontend Engineer", True),
        (["Frontend Engineer"], "QA Automation Engineer", False),
        (["Data Analyst"], "Product Analyst", True),
        (["Data Analyst"], "Account Executive", False),
        (["Machine Learning Engineer"], "Software Engineer", False),
        (["Backend Engineer"], "Software Engineer", True),
        (["Software Engineer"], "Solutions Engineer, APAC", False),
        (["Solutions Engineer"], "Solutions Engineer, APAC", True),
        (["Backend Engineer"], "Computer Vision Engineer", False),
        (["Software Engineer"], "Perception Engineer", False),
        (["Machine Learning Engineer"], "Computer Vision Engineer", True),
        (["Machine Learning Engineer"], "AI Research Engineer (Multi-Modal Agents)", True),
        (["Machine Learning Engineer"], "AI Developer", True),
        (["Machine Learning Engineer"], "AI Inference Engineer", True),
        (["Machine Learning Engineer"], "AI Solutions Engineer", False),
        (["Data Scientist"], "Senior Applied Scientist - Demand Forecast", True),
        (["Machine Learning Engineer"], "AI Product Manager", False),
        (["Machine Learning Engineer"], "Data Operations Manager", False),
    ],
)
def test_role_family(roles, title, ok):
    profile = PK_REMOTE.model_copy(update={"target_roles": roles})
    assert fit(profile, _posting(title, ["Remote - Worldwide"], workplace_type="remote")).ok is ok


def test_experience_from_free_text_dates():
    profile = ProfileSnapshot(
        work_history=[
            {"start_date": "Jul 2021", "end_date": "Dec 2022"},
            {"start_date": "Jan 2023", "end_date": "Present"},
        ]
    )
    assert experience_years(profile, now=datetime(2026, 10, 31, tzinfo=UTC)) == 5.3
    assert experience_years(ProfileSnapshot()) is None


def test_recent_graduate_with_no_job_is_early_career():
    now = datetime(2026, 10, 31, tzinfo=UTC)
    fresh = ProfileSnapshot(education=[{"degree": "BSc", "end_date": "Jun 2026"}])
    assert experience_years(fresh, now=now) == 0.3
    studying = ProfileSnapshot(education=[{"degree": "BSc", "end_date": "Present"}])
    assert experience_years(studying, now=now) == 0.0
    old = ProfileSnapshot(education=[{"degree": "BSc", "end_date": "2012"}])
    assert experience_years(old, now=now) is None
    undated = ProfileSnapshot(education=[{"degree": "BSc"}])
    assert experience_years(undated, now=now) is None


def test_graduate_is_not_offered_senior_roles():
    graduate = ProfileSnapshot(education=[{"end_date": "Jun 2026"}])
    assert seniority_fit(graduate, _posting("Senior Backend Engineer")).ok is False
    assert seniority_fit(graduate, _posting("Backend Engineer")).ok is True


def test_experience_counts_months_worked_not_the_span():
    """The 2026-11-05 resume: short-year dates, a gap, an overlap and a fellowship."""
    profile = ProfileSnapshot(
        work_history=[
            {"title": "Software Engineer", "start_date": "Sep '25", "end_date": "Present"},
            {"title": "Software Engineer", "start_date": "Apr '25", "end_date": "Sep '25"},
            {"title": "Full Stack Developer", "start_date": "Nov '23", "end_date": "Dec '24"},
            {"title": "SWE Fellow", "start_date": "Jul '23", "end_date": "Oct '23"},
            {"title": "Frontend Developer", "start_date": "Dec '22", "end_date": "Jun '23"},
        ],
        summary="Engineer with 9 years of experience.",
    )

    # 7 + 4 at half + 14 + 20 (Apr '25 to Nov '26, the overlap once) = 43 months.
    assert experience_years(profile, now=datetime(2026, 11, 5, tzinfo=UTC)) == 3.6


@pytest.mark.parametrize(
    ("start", "end", "years"),
    [("09/2024", "08/2025", 1.0), ("2024", "2024", 1.0), ("March 2025", "", 0.8)],
)
def test_experience_reads_the_common_date_forms(start, end, years):
    profile = ProfileSnapshot(work_history=[{"start_date": start, "end_date": end}])
    assert experience_years(profile, now=datetime(2025, 11, 15, tzinfo=UTC)) == years


def test_without_dated_jobs_the_summary_says_how_long():
    profile = ProfileSnapshot(summary="Full-stack engineer with 3+ years of experience.")
    assert experience_years(profile) == 3.0


def test_a_company_offer_counts_unless_the_posting_says_no():
    moving = ProfileSnapshot(
        target_roles=["Backend Engineer"],
        work_preference=["relocation"],
        location="Lahore, Pakistan",
        regions=["uk"],
        work_history=[{"start_date": "2020", "end_date": "Present"}],
    )
    london = dict(title="Backend Engineer", locations=["London"], country="GB")
    sponsors = SourcingCompanyEvidence(visa_sponsorship="offered", uk_licensed_sponsor=True)
    verdict = fit(moving, _posting(**london), sponsors)
    assert verdict.ok
    assert verdict.reason == "London, with visa sponsorship (company); UK licensed sponsor"
    assert not fit(moving, _posting(**london, visa_sponsorship="not_offered"), sponsors).ok
    # The register alone is a label, never an offer.
    assert not fit(moving, _posting(**london), SourcingCompanyEvidence(uk_licensed_sponsor=True)).ok


def test_relocation_help_does_not_outweigh_an_explicit_no_visa():
    moving = ProfileSnapshot(
        target_roles=["Backend Engineer"],
        work_preference=["relocation"],
        location="Lahore, Pakistan",
        regions=["europe"],
        work_history=[{"start_date": "2020", "end_date": "Present"}],
    )
    amsterdam = dict(title="Backend Engineer", locations=["Amsterdam"])
    no_visa = SourcingCompanyEvidence(visa_sponsorship="not_offered", relocation_support="offered")
    assert not fit(moving, _posting(**amsterdam), no_visa).ok
    helps = SourcingCompanyEvidence(relocation_support="offered")
    # A hub city alone places the posting in the chosen region.
    assert fit(moving, _posting(**amsterdam), helps).ok


@pytest.mark.parametrize(
    ("roles", "skills", "title", "ok"),
    [
        (
            ["Software Engineer", "Full Stack Engineer"],
            ["React"],
            "Technical Support Engineer II",
            False,
        ),
        (["Data Analyst", "Analytics Engineer"], ["SQL"], "IT Support Engineer", False),
        (["Backend Engineer", "Python Developer"], ["Python", "Django"], "PHP Developer", False),
        (
            ["Frontend Engineer"],
            ["React", "TypeScript"],
            "Web Frontend Engineer - JS, CSS, React",
            True,
        ),
        (["Backend Engineer"], ["Python"], "Senior Backend Engineer", True),
        (["Backend Engineer"], ["C#", ".NET"], "Backend Engineer (.NET)", True),
        (["Backend Engineer"], ["Python"], "Senior .NET Developer", False),
    ],
)
def test_support_roles_and_other_stacks_are_not_matches(roles, skills, title, ok):
    profile = PK_REMOTE.model_copy(update={"target_roles": roles, "skills": skills})
    posting = _posting(title, ["Remote - Worldwide"], workplace_type="remote")
    assert fit(profile, posting).ok is ok


@pytest.mark.parametrize(
    ("title", "ok"),
    [
        ("Backend Engineer", True),
        ("Full Stack Developer", True),
        ("Software Engineer", True),
        ("Site Reliability Engineer", False),
        ("Cloud Platform Engineer", False),
        ("Data Engineer", False),
    ],
)
def test_a_generic_software_target_takes_product_engineering_only(title, ok):
    profile = ProfileSnapshot(target_roles=["Software Engineer"], skills=["Python"])

    assert role_fit(profile, _posting(title=title)).ok is ok


def test_a_posting_naming_none_of_the_persons_skills_does_not_fit():
    profile = ProfileSnapshot(target_roles=["Software Engineer"], skills=["python", "React"])

    java = _posting(title="Software Engineer", skills=["Java", "Spring", "Kafka"])
    python = _posting(title="Software Engineer", skills=["Java", "Python", "Kafka"])
    thin = _posting(title="Software Engineer", skills=["Java", "Kafka"])

    assert skills_fit(profile, java).reason == "none of the skills it asks for"
    assert skills_fit(profile, python).ok
    assert skills_fit(profile, thin).ok
    assert skills_fit(ProfileSnapshot(), java).ok


@pytest.mark.parametrize(
    ("posting", "ok"),
    [
        (_posting(locations=["Remote, India"], workplace_type="remote"), False),
        (_posting(locations=["Bengaluru"], country="IN", workplace_type="onsite"), False),
        # Open to Pakistan too: only India is left out.
        (
            _posting(locations=["Remote - India", "Remote - Pakistan"], workplace_type="remote"),
            True,
        ),
        (_posting(locations=["Remote (APAC)"], workplace_type="remote"), True),
        (_posting(locations=["Remote - Worldwide"], workplace_type="remote"), True),
    ],
)
def test_a_role_only_in_a_place_left_out_never_fits(posting, ok):
    person = PK_REMOTE.model_copy(update={"excluded_places": ["IN"]})
    verdict = fit(person, posting)
    assert verdict.ok is ok
    if not ok:
        assert verdict.reason.endswith("is a place you left out")


def test_a_region_left_out_covers_its_countries():
    moving = ProfileSnapshot(
        target_roles=["Frontend Engineer"],
        work_preference=["relocation"],
        location="Lahore, Pakistan",
        excluded_places=["middle_east"],
    )
    offer = dict(relocation_support="offered")
    assert not fit(moving, _posting(locations=["Dubai"], country="AE", **offer)).ok
    assert fit(moving, _posting(locations=["Berlin"], country="DE", **offer)).ok


US_DESIGNER = ProfileSnapshot(
    target_roles=["Product Designer"],
    work_preference=["remote", "onsite"],
    location="New York, New York, United States",
    work_history=[{"start_date": "Mar 2020", "end_date": "Present"}],
)


@pytest.mark.parametrize(
    "locations",
    [
        # Rejected as "no place" before 2026-11-14 (the scan of a New York
        # profile matched nothing): the country sits inside a longer text.
        ["USA Remote"],
        ["Remote - US"],
        ["San Mateo, CA United States"],
    ],
)
def test_a_country_named_inside_a_location_counts(locations):
    assert fit(US_DESIGNER, _posting("Product Designer", locations)).ok


@pytest.mark.parametrize("locations", [["Remote - Latin America"], ["Remote, CA"]])
def test_neither_latin_america_nor_ca_reads_as_the_united_states(locations):
    assert not fit(US_DESIGNER, _posting("Product Designer", locations)).ok


def test_a_location_field_listing_several_places_counts_each():
    berlin = ProfileSnapshot(
        target_roles=["Data Analyst"],
        work_preference=["onsite"],
        location="Berlin, Germany",
        work_history=[{"start_date": "Jan 2021", "end_date": "Present"}],
    )
    posting = _posting(
        "Data Analyst, Marketing",
        ["Germany - Berlin; London, England, United Kingdom; Spain - Madrid"],
        country="ES",
    )
    assert fit(berlin, posting).ok


@pytest.mark.parametrize(
    ("targets", "title", "ok"),
    [
        (["Frontend Engineer"], "Senior Engineering Manager, Grafana Frontend", False),
        (["Frontend Engineer"], "Software Engineering Manager, Cloud Engineering", False),
        (["Engineering Manager"], "Senior Engineering Manager, Grafana Frontend", True),
        (["Frontend Engineer"], "Senior Frontend Engineer", True),
        (["Data Analyst"], "Data Analytics and Insights Manager", False),
        (["Data Analyst"], "Business Intelligence Manager", False),
        (["Data Analyst"], "Data Analyst, Insights", True),
        (["Analytics Manager"], "Data Analytics and Insights Manager", True),
        (["Data Analyst"], "Data Analyst Manager", False),
        (["Data Analyst"], "Manager of Data Analytics", False),
        (["Data Analyst Manager"], "Data Analyst Manager", True),
    ],
)
def test_a_people_manager_role_fits_only_a_manager_target(targets, title, ok):
    person = ProfileSnapshot(target_roles=targets, skills=["React"])
    assert role_fit(person, _posting(title)).ok is ok


def test_a_company_page_role_keeps_its_relocation_offer():
    from app.schemas.dossier import RolePosting
    from app.services.role_fit import fitting_roles

    moving = ProfileSnapshot(
        target_roles=["Full Stack Engineer"],
        work_preference=["relocation"],
        location="Lahore, Pakistan",
        regions=["europe"],
        work_history=[{"start_date": "Jun 2022", "end_date": "Present"}],
    )
    role = RolePosting(
        title="Software Engineer, Web (Full stack)",
        url="https://jobs.example/1",
        location="Paris",
        country="FR",
        relocation_support="offered",
    )
    # Before 2026-11-14 the company page dropped the offer and said no role fit.
    assert [f.title for f in fitting_roles(moving, [role])] == [role.title]


@pytest.mark.parametrize(
    ("profile", "posting", "ok"),
    [
        # Nothing known yet (right after onboarding): remote openings show,
        # saying what to add; an onsite one somewhere is still a guess.
        (
            ProfileSnapshot(target_roles=["Frontend Engineer"]),
            _posting(country="US", workplace_type="remote"),
            True,
        ),
        (
            ProfileSnapshot(target_roles=["Frontend Engineer"]),
            _posting(locations=["Berlin"], country="DE", workplace_type="onsite"),
            False,
        ),
        # Remote chosen, country unknown: still shown, still asking.
        (
            ProfileSnapshot(target_roles=["Frontend Engineer"], work_preference=["remote"]),
            _posting(locations=["Remote"]),
            True,
        ),
        # Onsite only and no country: nothing to check against.
        (
            ProfileSnapshot(target_roles=["Frontend Engineer"], work_preference=["onsite"]),
            _posting(locations=["Remote"]),
            False,
        ),
        # Country known, preference unknown: either way, in that country.
        (
            ProfileSnapshot(target_roles=["Frontend Engineer"], location="Dubai, UAE"),
            _posting(locations=["Dubai"], country="AE", workplace_type="onsite"),
            True,
        ),
        (
            ProfileSnapshot(target_roles=["Frontend Engineer"], location="Dubai, UAE"),
            _posting(locations=["London"], country="GB", workplace_type="onsite"),
            False,
        ),
        # A place the person left out stays out.
        (
            ProfileSnapshot(target_roles=["Frontend Engineer"], excluded_places=["US"]),
            _posting(country="US", workplace_type="remote"),
            False,
        ),
    ],
)
def test_what_the_person_has_not_said_is_unknown_not_no(profile, posting, ok):
    verdict = fit(profile, posting)
    assert verdict.ok is ok
    if ok and not profile.location:
        assert "Add your country" in verdict.reason


@pytest.mark.parametrize(
    ("target", "title", "ok"),
    [
        # Any kind of job, not only software: the words of the role decide.
        ("Registered Nurse", "ICU Nurse", True),
        ("Registered Nurse", "Nursing Assistant", False),
        ("Accountant", "Senior Accountant", True),
        ("Accountant", "Backend Engineer", False),
        ("Teacher", "Math Teacher", True),
        ("Primary School Teacher", "Primary Teacher", True),
        ("Primary Teacher", "Primary School Teacher", True),
        ("Primary School Teacher", "Teacher of Islamic Studies (Primary)", True),
        ("Primary School Teacher", "Secondary Teacher", False),
        ("Primary School Teacher", "Primary School Principal", False),
        ("Marketing Manager", "Product Marketing Manager", True),
        ("Marketing Manager", "Office Manager", False),
        # A manager or analyst target is not a software target.
        ("Marketing Manager", "Frontend Engineer", False),
        ("Financial Analyst", "Financial Analyst II", True),
        ("Financial Analyst", "Data Analyst", False),
        # Another engineering discipline is not software engineering.
        ("Civil Engineer", "Senior Civil Engineer", True),
        ("Civil Engineer", "Software Engineer", False),
        ("Electrical Engineer", "Electrical Design Engineer", True),
        ("Electrical Engineer", "Frontend Engineer", False),
        ("Mechanical Engineer", "Mechanical Engineer II", True),
        ("Mechanical Engineer", "Electrical Engineer", False),
        # Software targets keep the family rules.
        ("Product Engineer", "Full Stack Engineer", True),
        ("Sales Manager", "Account Executive", True),
    ],
)
def test_roles_outside_software_match_on_their_own_words(target, title, ok):
    person = ProfileSnapshot(target_roles=[target])
    assert role_fit(person, _posting(title)).ok is ok


@pytest.mark.parametrize(
    ("target", "title", "ok"),
    [
        # Engineers outside software are not offered software work.
        ("Site Engineer", "Frontend Engineer", False),
        ("Project Engineer", "Backend Engineer", False),
        ("HVAC Engineer", "Full Stack Engineer", False),
        ("Design Engineer", "Software Engineer", False),
        ("Engineer", "Site Engineer", False),
        # A title that adds a word naming another job is that other job.
        ("Architect", "Software Architect", False),
        ("Nurse", "Nurse Recruiter", False),
        ("Accountant", "Accountant Recruiter", False),
        # Software rules do not trip roles outside software.
        ("Store Manager", "Store Manager, Lahore", True),
        ("Marketing Manager", "Marketing Manager, EMEA", True),
        # Nor a product or QA manager: the job they asked for, whatever follows the comma.
        ("Product Manager", "Product Manager, Payments", True),
        ("Product Manager", "Group Product Manager, Finance Technology", True),
        ("Senior Product Manager", "Product Manager, Growth", True),
        ("QA Manager", "QA Manager, Mobile Apps", True),
        ("Product Manager", "Engineering Manager, Product", False),
        ("Product Manager", "QA Manager, Payments", False),
        ("Product Designer", "Product Manager, Design", False),
        ("Accountant", "SAP Accountant", True),
        ("Site Engineer", "Senior Site Engineer", True),
        ("Frontend Engineer", "Engineering Manager, Frontend", False),
    ],
)
def test_fields_are_kept_apart(target, title, ok):
    assert role_fit(ProfileSnapshot(target_roles=[target]), _posting(title)).ok is ok


@pytest.mark.parametrize(
    ("home", "locations", "workplace", "ok"),
    [
        ("22 Deansgate, Manchester, United Kingdom", ["London, United Kingdom"], "onsite", False),
        ("Manchester, United Kingdom", ["London Office, United Kingdom"], "hybrid", False),
        ("Manchester, United Kingdom", ["Manchester, M13 9NL, United Kingdom"], "onsite", True),
        # Several offices, one of them theirs.
        ("Manchester, United Kingdom", ["London", "Manchester"], "onsite", True),
        # A town we cannot place may be next door.
        ("Manchester, United Kingdom", ["Salford, United Kingdom"], "onsite", True),
        ("Stockport, United Kingdom", ["Manchester, United Kingdom"], "onsite", True),
        ("Manchester, United Kingdom", ["United Kingdom"], "onsite", True),
        ("Islamabad, Pakistan", ["Rawalpindi, Pakistan"], "onsite", True),
        ("Lahore, Pakistan", ["Karachi, Pakistan"], "hybrid", False),
        ("New York, NY, United States", ["NYC"], "onsite", True),
    ],
)
def test_an_in_person_job_in_another_big_city_does_not_fit(home, locations, workplace, ok):
    nurse = ProfileSnapshot(
        target_roles=["Nurse"], work_preference=["onsite", "hybrid"], location=home
    )
    country = {"Kingdom": "GB", "Pakistan": "PK", "States": "US"}[home.split()[-1]]
    posting = _posting("Nurse", locations, country=country, workplace_type=workplace)
    assert location_fit(nurse, posting).ok is ok
    if not ok:
        assert location_fit(nurse, posting).reason == "in another city"
        moving = nurse.model_copy(update={"work_preference": ["onsite", "relocation"]})
        assert location_fit(moving, posting.model_copy(update={"workplace_type": "onsite"})).ok


def test_a_job_elsewhere_that_can_be_done_remotely_still_fits():
    person = ProfileSnapshot(
        target_roles=["Backend Engineer"],
        work_preference=["remote", "hybrid"],
        location="Manchester, United Kingdom",
    )
    posting = _posting("Backend Engineer", ["London, United Kingdom", "Remote - UK"], country="GB")
    assert location_fit(person, posting).ok


@pytest.mark.parametrize(
    ("targets", "years", "title", "ok"),
    [
        (["Junior Data Analyst"], None, "Experienced Data Analyst", False),
        (["Junior Data Analyst"], None, "Senior Data Analyst", False),
        (["Junior Data Analyst"], None, "Data Analyst", True),
        (["Data Analyst"], None, "Experienced Data Analyst", True),
        (["Data Analyst"], None, "Senior Data Analyst", True),
        (["Data Analyst"], 1, "Experienced Data Analyst", False),
        (["Data Analyst"], 4, "Experienced Data Analyst", True),
        (["Data Analyst"], 1, "Snr Data Analyst", False),
        (["Data Analyst"], 1, "Data Analyst Team Leader", False),
        (["Data Analyst"], 4, "Data Analyst Team Leader", True),
        (["Retail Team Leader"], 1, "Retail Team Leader", True),
        (["Marketing Assistant"], 1, "Lead Generation Assistant", True),
    ],
)
def test_someone_starting_out_is_not_offered_an_experienced_role(targets, years, title, ok):
    person = ProfileSnapshot(target_roles=targets, stated_years=years)
    assert seniority_fit(person, _posting(title)).ok is ok
