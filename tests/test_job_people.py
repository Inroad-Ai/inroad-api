"""Finding someone to write to about one saved job: the team page, then the web,
then the other ways in. Nobody is guessed."""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import uuid4

import pytest

from app.db import companies as companies_db
from app.db import people as people_db
from app.db import pipeline_run as pipeline_run_db
from app.models.person import Person as PersonModel
from app.pipelines.state import MatchCandidate
from app.schemas.dossier import CompanyDossier, HiringResult, HomepageResult, Person
from app.schemas.sourcing import SourcingPeopleList
from app.services import companies as companies_service
from app.services import contact_picker, contacts, job_people, people_search
from app.services.people_search import FoundOnWeb, WebPeopleSearch
from app.services.sourcing_client import SourcingUnavailable
from tests.goal_helpers import goal_id_for
from tests.helpers import make_user


def _found(name, title, org, **values) -> FoundOnWeb:
    return FoundOnWeb(
        name=name, title=title, org=org, sources=[{"url": "https://talks.example/1"}], **values
    )


def test_only_people_at_this_very_company_are_kept():
    found = [
        _found("Ada Lovelace", "Head of Finance", "Acme Ltd"),
        _found("Bo Diddley", "Head of Finance", "Acme Nigeria"),
        _found("Cy Young", "Recruiter", None, org_domain="www.acme.org"),
        _found("Dee Dee", None, "Acme"),
        _found("Prince", "Recruiter", "Acme"),
        FoundOnWeb(name="No Page", title="Recruiter", org="Acme"),
    ]
    kept = people_search.people_at(found, company="Acme", domain="acme.org")
    assert [p.name for p in kept] == ["Ada Lovelace", "Cy Young"]
    assert kept[0].source_url == "https://talks.example/1" and kept[0].email is None


def test_someone_a_page_shows_has_left_is_not_kept():
    def kept(quote="Ada Lovelace", url="https://talks.example/1"):
        person = FoundOnWeb(
            name="Ada Lovelace",
            title="Head of Data",
            org="Acme",
            sources=[{"url": url, "quote": quote}],
        )
        return bool(people_search.people_at([person], company="Acme", domain="acme.org"))

    assert kept()
    assert kept("Acme appoints Ada Lovelace as Head of Data")
    assert kept("Ada Lovelace joins Acme as Head of Data")
    assert not kept("Globex appoints Ada Lovelace new Chief Data Officer")
    assert not kept("Ada Lovelace joins Globex")
    assert not kept("Ada Lovelace, former Head of Data")
    assert not kept(url="https://files.example/documents/220216_ada_EN.pdf")
    assert not kept(url="https://news.example/2019/05/ada")
    assert not kept(url="https://www.charleston-sc.gov/m/directory")
    assert not kept("RD Ada Lovelace Acme Finance Manager")
    assert kept("Ada Lovelace - Finance Director | Acme", "https://www.acme.org/team/ada")
    assert kept(url=f"https://news.example/{datetime.now(UTC).year}/05/ada")


def test_a_branch_abroad_or_another_employers_team_page_is_not_the_company():
    def kept(*pages, country="GB"):
        person = FoundOnWeb(
            name="Ada Lovelace",
            title="Head of Finance",
            org="Acme",
            sources=[{"url": url, "quote": quote} for url, quote in pages],
        )
        return bool(
            people_search.people_at([person], company="Acme", domain="acme.org", country=country)
        )

    name = "Ada Lovelace"
    news = ("https://news.example/ada-acme", name)
    assert kept(news)
    assert kept(("https://slides.example/p/acme-uk/", name))
    assert kept(("https://news.example/1", "Ada Lovelace of Acme in Berlin"))
    assert kept(("https://news.example/1", "Ada Lovelace, Acme IT director"))
    assert kept(("https://www.acme.org/our-team/ada", name))
    assert not kept(("https://slides.example/p/acme-nigeria/", name))
    assert kept(("https://slides.example/p/acme-nigeria/", name), country="NG")
    assert not kept(("https://slides.example/p/1", "Ada Lovelace, Acme South Africa"))
    # One page saying where they work now outweighs an older article.
    assert not kept(news, ("https://www.globex.org/about/our-team/ada", name))


def test_someone_confirmed_to_be_there_leaves_out_those_who_could_not_be():
    ada, bo = (_found(name, "Recruiter", "Acme") for name in ("Ada Lovelace", "Bo Diddley"))
    ada.at_employer = bo.at_employer = "unclear"

    def kept():
        return [
            p.name for p in people_search.people_at([ada, bo], company="Acme", domain="acme.org")
        ]

    assert kept() == ["Ada Lovelace", "Bo Diddley"]
    bo.at_employer = "current"
    assert kept() == ["Bo Diddley"]


def test_only_the_companys_own_team_page_needs_no_warning():
    def said(url, source=people_search.SOURCE):
        person = PersonModel(name="Ada Lovelace", source=source, source_url=url)
        return people_search.reason("Leads data here.", person, domain="acme.org")

    assert said("https://www.acme.org/our-team/ada") == "Leads data here."
    assert said("https://acme.org/people") == "Leads data here."
    assert said("https://acme.org/about", source="company-site") == "Leads data here."
    blog = said("https://tech.acme.org/a-talk-from-years-ago")
    assert blog.endswith("Named on tech.acme.org, so check they still work there.")
    assert "Named on talks.example" in said("https://talks.example/team/ada")


def test_the_question_carries_the_company_and_the_job_only():
    body = people_search.request_body(
        run_id=uuid4(), company="Acme", domain="acme.org", title="Finance Manager"
    )
    assert set(body) == {"request_id", "who", "why", "plan", "employer"}
    assert body["employer"] == {"name": "Acme", "domain": "acme.org"}
    assert body["who"] == "Finance Manager or recruiter at Acme"


@pytest.mark.parametrize(
    ("role", "department"),
    [
        ("Senior Accountant", "finance"),
        ("Registered Nurse", "healthcare"),
        ("Marketing Manager", "marketing"),
        ("Backend Engineer", "engineering"),
        ("Mechanical Engineer", "engineering"),
        ("Data Scientist", "data"),
        ("Office Administrator", "general"),
    ],
)
def test_the_team_that_hires_is_the_jobs_own(role, department):
    assert contact_picker.department(role) == department


@pytest.fixture
async def job(db_session, monkeypatch):
    user = await make_user(db_session, "people@example.com")
    goal = await goal_id_for(db_session, user)
    company = await companies_service.save_candidate(
        db_session,
        user_id=user,
        goal_id=goal,
        candidate=MatchCandidate(domain="acme.org", matched_role_title="Accountant"),
    )
    await companies_service.save_research_result(
        db_session,
        user_id=user,
        goal_id=goal,
        dossier=CompanyDossier(
            domain="acme.org",
            homepage=HomepageResult(
                url="https://acme.org",
                final_url="https://acme.org",
                status_code=200,
                linkedin_url="https://www.linkedin.com/company/acme",
            ),
            hiring=HiringResult(
                is_hiring=True, company_name="Acme", company_careers_url="https://acme.org/jobs"
            ),
        ),
    )
    listing = SourcingPeopleList.model_validate(
        {"domain": "acme.org", "company_channels": [{"kind": "email", "value": "info@acme.org"}]}
    )

    class Job:
        page = listing
        web: list[FoundOnWeb] | Exception = []

        async def run(self):
            run = await pipeline_run_db.create_pipeline_run(
                db_session,
                user_id=user,
                goal_id=goal,
                kind=job_people.KIND,
                params={"company_id": str(company_id)},
                subject=str(company_id),
            )
            await job_people.find(db_session, user_id=user, goal_id=goal, run_id=run.id)
            return await job_people.latest(
                db_session, user_id=user, goal_id=goal, company_id=company_id
            )

        async def company(self):
            return await companies_db.get_company(
                db_session, user_id=user, goal_id=goal, company_id=company_id
            )

        async def list_person(self, name, title, url):
            person = Person(
                name=name,
                role_category="executive",
                title=title,
                source="company-site",
                source_url=url,
            )
            await people_db.upsert_people(
                db_session, user_id=user, goal_id=goal, company_id=company_id, people=[person]
            )
            await self.repick()
            await db_session.commit()

        async def picks(self):
            rows = await people_db.list_people_for_company(
                db_session, user_id=user, goal_id=goal, company_id=company_id
            )
            return [row.name for row in rows if row.contact_rank]

        async def reason(self):
            rows = await people_db.list_people_for_company(
                db_session, user_id=user, goal_id=goal, company_id=company_id
            )
            return next(row.contact_reason for row in rows if row.contact_rank)

        async def repick(self):
            await contacts.repick_contacts(
                db_session, user_id=user, goal_id=goal, company_id=company_id
            )

    company_id = company.id
    state = Job()

    async def stage():
        view = await job_people.latest(
            db_session, user_id=user, goal_id=goal, company_id=company_id
        )
        return view.stage

    async def team_page(domain, request_id, **_):
        assert await stage() == "team_page"
        if isinstance(state.page, Exception):
            raise state.page
        return state.page

    class Client:
        async def search(self, body, *, timeout):
            assert await stage() == "web"
            if isinstance(state.web, Exception):
                raise state.web
            return WebPeopleSearch(id=uuid4(), status="completed", people=state.web)

        async def aclose(self):
            pass

    monkeypatch.setattr(job_people, "collect_people", team_page)
    monkeypatch.setattr(
        job_people.WebPeopleClient, "from_settings", classmethod(lambda c: Client())
    )
    return state


async def test_a_person_found_on_the_web_becomes_the_pick(job):
    job.web = [_found("Ada Lovelace", "Finance Manager", "Acme")]
    done = await job.run()
    assert (done.found, await job.picks()) == (1, ["Ada Lovelace"])
    assert "Named on talks.example, so check" in await job.reason()


async def test_nobody_listed_says_so_and_hands_back_the_other_ways(job):
    done = await job.run()
    assert (done.found, done.stage, await job.picks()) == (0, None, [])
    assert [(way.kind, way.value) for way in done.ways] == [
        ("careers", "https://acme.org/jobs"),
        ("linkedin", "https://www.linkedin.com/company/acme"),
        ("email", "info@acme.org"),
    ]


async def test_one_place_down_does_not_end_the_search(job):
    job.page = SourcingUnavailable("busy")
    job.web = [_found("Ada Lovelace", "Finance Manager", "Acme")]
    await job.run()
    assert await job.picks() == ["Ada Lovelace"]


async def test_both_places_down_is_not_called_nobody_listed(job):
    job.page = SourcingUnavailable("busy")
    job.web = SourcingUnavailable("busy")
    with pytest.raises(job_people.AppError) as failed:
        await job.run()
    assert failed.value.code == "people_search_unavailable"


async def test_a_company_that_cannot_be_read_is_still_looked_up_on_the_web(job, monkeypatch):
    async def never_read(*_args, **_kwargs):
        return [], 0

    async def refused(domain):
        raise SourcingUnavailable("busy")

    monkeypatch.setattr(job_people.research_run_db, "list_research_runs", never_read)
    monkeypatch.setattr(job_people, "research_via_sourcing", refused)
    job.page = SourcingUnavailable("busy")
    job.web = [_found("Ada Lovelace", "Finance Manager", "Acme")]
    await job.run()
    assert await job.picks() == ["Ada Lovelace"]


async def test_another_countrys_office_is_not_picked_for_a_job_here(job, db_session):
    company = await job.company()
    company.match_facts = {"place": "London, United Kingdom"}
    await db_session.commit()
    await job.list_person("Bo Diddley", "Finance Director", "https://acme.org/bd/our-people")
    job.web = [_found("Ada Lovelace", "Finance Manager", "Acme")]
    await job.run()
    assert await job.picks() == ["Ada Lovelace"]
