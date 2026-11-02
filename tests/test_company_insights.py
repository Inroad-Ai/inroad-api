from app.pipelines.state import ProfileSnapshot
from app.schemas.dossier import Person, PersonRole, PostingContact, RolePosting
from app.services.company_insights import role_team, skill_match, target_posting
from app.services.role_fit import fitting_roles

PROFILE = ProfileSnapshot(target_roles=["Backend Engineer"], skills=["python", "Postgres", "k8s"])


def _posting(**fields) -> RolePosting:
    return RolePosting(title="Backend Engineer", url="https://b/1", **fields)


def test_skills_are_compared_with_the_postings_own():
    posting = _posting(skills=["Python", "PostgreSQL", "Kubernetes", "Kafka"])

    match = skill_match(PROFILE, posting, company_stack=["Ruby"])

    assert match is not None
    assert (match.matched, match.missing, match.basis) == (
        ["Python", "PostgreSQL", "Kubernetes"],
        ["Kafka"],
        "posting",
    )
    assert match.role_title == "Backend Engineer"


def test_the_company_stack_stands_in_when_the_posting_names_none():
    match = skill_match(PROFILE, _posting(), company_stack=["Python", "Go", "python"])

    assert match is not None
    assert (match.matched, match.missing, match.basis) == (["Python"], ["Go"], "company")


def test_nothing_to_compare_is_no_match():
    assert skill_match(PROFILE, _posting(), company_stack=[]) is None
    assert skill_match(ProfileSnapshot(), _posting(skills=["Python"]), []) is None


def test_the_matched_posting_is_found_by_its_url_first():
    postings = [_posting(), RolePosting(title="Backend Engineer II", url="https://b/2")]

    assert target_posting("Backend Engineer", "https://b/2", postings).url == "https://b/2"
    assert target_posting("Backend Engineer", None, postings).url == "https://b/1"
    assert target_posting(None, None, postings) is None


def test_the_team_says_who_the_role_reports_to_and_how_many_work_there():
    posting = _posting(
        department="Platform",
        contacts=[
            PostingContact(
                relation="reports_to", title="Head of Platform", excerpt="Reports to the Head."
            )
        ],
    )
    people = [
        Person(name="A", role_category=PersonRole.employee, title="Software Engineer", source="s"),
        Person(name="B", role_category=PersonRole.executive, title="CFO", source="s"),
    ]

    team = role_team("Backend Engineer", posting, people)

    assert team is not None
    assert (team.department, team.reports_to, team.team_size) == ("Platform", "Head of Platform", 1)


def test_a_posting_that_says_nothing_about_its_team_has_none():
    assert role_team("Backend Engineer", _posting(), []) is None
    assert role_team("Backend Engineer", None, []) is None


def test_fitting_jobs_come_closest_to_the_target_roles_first():
    profile = ProfileSnapshot(
        target_roles=["Backend Engineer"],
        work_preference=["remote"],
        location="Lahore, Pakistan",
        skills=["Python"],
    )
    remote = {"location": "Remote - Worldwide", "workplace_type": "remote"}
    postings = [
        RolePosting(title="Software Engineer", url="https://b/1", **remote),
        RolePosting(title="Backend Engineer, Billing", url="https://b/2", **remote),
        RolePosting(
            title="Backend Engineer, Python", url="https://b/3", skills=["Python"], **remote
        ),
    ]

    assert [role.url for role in fitting_roles(profile, postings)] == [
        "https://b/3",
        "https://b/2",
        "https://b/1",
    ]


def test_openings_sharing_one_careers_page_link_are_all_kept():
    profile = ProfileSnapshot(
        target_roles=["Backend Engineer"], work_preference=["remote"], location="Lahore, Pakistan"
    )
    page = "https://acme.com/careers"
    postings = [
        RolePosting(
            title="Backend Engineer",
            url=page,
            location="Remote - Worldwide",
            workplace_type="remote",
        ),
        RolePosting(
            title="Backend Engineer, MTA",
            url=page,
            location="Remote - Worldwide",
            workplace_type="remote",
        ),
    ]

    assert [role.title for role in fitting_roles(profile, postings)] == [
        "Backend Engineer",
        "Backend Engineer, MTA",
    ]
