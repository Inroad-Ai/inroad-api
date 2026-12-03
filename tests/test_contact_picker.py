import pytest

from app.schemas.dossier import Person, PersonRole, PostingContact, RolePosting, SourcedLeader
from app.services.contact_picker import CompanySize, choose, company_size, role_category


def _person(name: str, title: str, role: PersonRole = PersonRole.employee) -> Person:
    return Person(name=name, role_category=role, title=title, source="company-site")


def _posting(title: str = "Backend Engineer", *contacts: PostingContact) -> RolePosting:
    return RolePosting(title=title, url="https://boards.example/1", contacts=list(contacts))


TEAM = [
    _person("Ada Founder", "Co-founder & CEO", PersonRole.co_founder),
    _person("Ben Tech", "CTO", PersonRole.executive),
    _person("Cara Lead", "Head of Engineering", PersonRole.executive),
    _person("Dan Talent", "Technical Recruiter", PersonRole.recruiter),
    _person("Eve Money", "CFO", PersonRole.executive),
    _person("Finn Sales", "VP Sales", PersonRole.executive),
]


def _names(size_text: str | None, *, people=TEAM, postings=(), role="Backend Engineer"):
    choice = choose(
        role=role, people=list(people), leaders=[], postings=list(postings), size_text=size_text
    )
    return [pick.person.name for pick in choice.picks]


@pytest.mark.parametrize(
    ("text", "size"),
    [
        ("11-50 employees", CompanySize.SMALL),
        ("about 300 people", CompanySize.MID),
        ("1,000+ employees", CompanySize.LARGE),
        (None, CompanySize.UNKNOWN),
        ("a growing team", CompanySize.UNKNOWN),
    ],
)
def test_company_size_reads_the_largest_number(text, size):
    assert company_size(text) == size


@pytest.mark.parametrize(
    ("open_roles", "size"),
    [
        (None, CompanySize.UNKNOWN),
        (3, CompanySize.UNKNOWN),
        (20, CompanySize.MID),
        (167, CompanySize.LARGE),
    ],
)
def test_many_openings_rule_out_a_small_company_when_size_is_unsaid(open_roles, size):
    assert company_size(None, open_roles) == size
    assert company_size("11-50 employees", open_roles) == CompanySize.SMALL


def test_a_small_company_starts_with_the_founder():
    assert _names("11-50 employees") == ["Ada Founder", "Ben Tech", "Cara Lead"]


def test_a_mid_size_company_starts_with_the_head_of_the_function():
    assert _names("51-200 employees") == ["Cara Lead", "Dan Talent", "Ben Tech"]


def test_a_large_company_starts_with_the_recruiter():
    assert _names("5,000+ employees")[0] == "Dan Talent"


def test_people_outside_the_function_are_never_picked():
    picked = _names("51-200 employees", people=TEAM[4:])

    assert picked == []


def test_the_person_the_posting_reports_to_comes_first():
    posting = _posting(
        "Backend Engineer",
        PostingContact(
            relation="reports_to",
            title="Chief Technology Officer",
            excerpt="You will report to our Chief Technology Officer.",
        ),
    )

    choice = choose(
        role="Backend Engineer", people=TEAM, leaders=[], postings=[posting], size_text="5,000+"
    )

    assert choice.picks[0].person.name == "Ben Tech"
    assert "reports to the Chief Technology Officer" in choice.picks[0].reason
    assert choice.search_title == "Chief Technology Officer"


def test_someone_the_posting_names_is_added_and_picked_first():
    posting = _posting(
        "Backend Engineer",
        PostingContact(
            relation="hiring_contact",
            name="Jane Doe",
            title="Hiring manager",
            email="jane@acme.com",
            excerpt="Hiring manager: Jane Doe.",
        ),
    )

    choice = choose(
        role="Backend Engineer", people=TEAM, leaders=[], postings=[posting], size_text=None
    )

    first = choice.picks[0]
    assert (first.person.name, first.person.email, first.person.source) == (
        "Jane Doe",
        "jane@acme.com",
        "job-posting",
    )
    assert first.reason == 'The "Backend Engineer" posting names them as the contact for it.'


def test_leaders_the_team_page_did_not_list_are_candidates():
    choice = choose(
        role="Backend Engineer",
        people=[],
        leaders=[SourcedLeader(name="Ola Builder", title="Founder")],
        postings=[],
        size_text="10 employees",
    )

    assert [p.person.name for p in choice.picks] == ["Ola Builder"]
    assert choice.picks[0].person.role_category == PersonRole.founder


def test_board_members_and_advisors_are_never_picked():
    choice = choose(
        role="Backend Engineer",
        people=TEAM[:1],
        leaders=[],
        postings=[],
        size_text="10 employees",
        excluded_names=frozenset({"Ada Founder"}),
    )

    assert choice.picks == []


def test_a_data_role_looks_for_data_and_engineering_leaders():
    people = [_person("Gus Data", "Head of Data"), _person("Hal Design", "Head of Design")]

    assert _names("100 employees", people=people, role="Data Analyst") == ["Gus Data"]


def test_the_search_title_follows_size_when_the_posting_names_nobody():
    choice = choose(role="Backend Engineer", people=[], leaders=[], postings=[], size_text="5000")

    assert choice.picks == []
    assert choice.search_title == "Technical Recruiter"


@pytest.mark.parametrize(
    ("title", "role"),
    [
        ("Co-founder", PersonRole.co_founder),
        ("Founder & CEO", PersonRole.founder),
        ("Talent Acquisition Partner", PersonRole.recruiter),
        ("People Operations", PersonRole.hr),
        ("VP of Engineering", PersonRole.executive),
        ("Software Engineer", PersonRole.employee),
        (None, PersonRole.employee),
    ],
)
def test_role_category_from_title(title, role):
    assert role_category(title) == role


def test_a_co_founder_cto_counts_as_the_engineering_chief():
    people = [_person("Tia Cto", "Co-founder, CTO", PersonRole.co_founder)]
    choice = choose(
        role="Backend Engineer", people=people, leaders=[], postings=[], size_text="51-200"
    )

    assert choice.picks[0].reason.startswith("Runs engineering")


def test_many_executives_rule_out_a_small_company_when_size_is_unsaid():
    assert company_size(None, executives=7) == CompanySize.LARGE
    assert company_size(None, executives=4) == CompanySize.MID
    assert company_size(None, executives=2) == CompanySize.UNKNOWN


def test_a_company_with_many_executives_gets_its_engineering_chief_not_its_ceo():
    leaders = [
        SourcedLeader(name="Alex", title="Co-founder and CEO"),
        SourcedLeader(name="Yaron", title="Chief Technology Officer"),
        SourcedLeader(name="Dan", title="Chief Operating Officer"),
        SourcedLeader(name="Joe", title="President and CFO"),
        SourcedLeader(name="Shuo", title="Co-founder and CRO"),
        SourcedLeader(name="Harish", title="Chief Risk Officer"),
    ]

    choice = choose(
        role="Backend Engineer", people=[], leaders=leaders, postings=[], size_text=None
    )

    assert [pick.person.name for pick in choice.picks] == ["Yaron"]
    assert choice.search_title == "Technical Recruiter"


FOUNDERS_ONLY = [
    _person("Piotr", "Co-Founder & Research", PersonRole.co_founder),
    _person("Mati", "Co-Founder", PersonRole.co_founder),
]


def test_a_large_company_with_only_founders_listed_gets_them_as_a_way_in():
    choice = choose(
        role="Backend Engineer",
        people=FOUNDERS_ONLY,
        leaders=[],
        postings=[],
        size_text=None,
        open_roles=109,
    )

    assert choice.fallback is True
    assert [pick.person.name for pick in choice.picks] == ["Piotr", "Mati"]
    assert all("A way in, not the hiring owner" in pick.reason for pick in choice.picks)
    assert all("at a large company" in pick.reason for pick in choice.picks)
    assert choice.search_title == "Technical Recruiter"


def test_a_real_pick_means_no_way_in_is_offered():
    choice = choose(
        role="Backend Engineer",
        people=[*FOUNDERS_ONLY, _person("Dan Talent", "Technical Recruiter", PersonRole.recruiter)],
        leaders=[],
        postings=[],
        size_text="5,000+ employees",
    )

    assert choice.fallback is False
    assert [pick.person.name for pick in choice.picks] == ["Dan Talent"]


def test_only_founders_are_offered_as_a_way_in():
    people = [_person("Eve Money", "CFO", PersonRole.executive), _person("Finn", "VP Sales")]

    choice = choose(
        role="Backend Engineer",
        people=people,
        leaders=[],
        postings=[],
        size_text="5,000+ employees",
    )

    assert (choice.picks, choice.fallback) == ([], False)


def test_a_founder_from_the_function_is_the_first_way_in():
    people = [
        _person("Mati", "Co-Founder", PersonRole.co_founder),
        _person("Ola", "Co-Founder, Engineering", PersonRole.co_founder),
    ]

    choice = choose(
        role="Backend Engineer",
        people=people,
        leaders=[],
        postings=[],
        size_text="5,000+ employees",
    )

    assert [pick.person.name for pick in choice.picks] == ["Ola", "Mati"]
