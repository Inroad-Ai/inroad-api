"""Facts read from a company's own home page, and from the founder's own Apollo
answer. No request leaves the machine."""

from __future__ import annotations

import httpx
import pytest

from app.pipelines.founder_customers.schemas.facts import CompanyFacts, SocialLink
from app.pipelines.founder_customers.schemas.founder import Competitor
from app.pipelines.founder_customers.services import company_pages, email_finder
from app.pipelines.founder_customers.services.company_pages import PagePolicy
from app.pipelines.founder_customers.services.email_finder import Answer, PersonFacts
from app.pipelines.founder_customers.services.emails import after_answer
from app.pipelines.founder_customers.services.page_facts import read_facts, social_link
from app.services.connectors.contact_match import ContactMatch
from tests.founder_customers.test_buyers import customer

PAGE = """<html><head><title>Larkspur | Help desk software</title>
<meta name="description" content="Support software for clinics.">
<link rel="icon" href="/favicon.ico"><link rel="apple-touch-icon" href="/touch.png">
<script type="application/ld+json">{"@graph": [{"@type": "WebSite", "name": "No"},
 {"@type": "Organization", "name": "Larkspur Health", "foundingDate": "2019-04-02",
  "industry": "Health software", "sameAs": ["https://www.linkedin.com/company/larkspur/"],
  "address": {"addressLocality": "Leeds", "addressCountry": {"name": "United Kingdom"}}}]}
</script></head><body>
<a href="https://twitter.com/intent/tweet?text=hi">Share</a>
<a href="https://x.com/larkspur">X</a><a href="https://linkedin.com/company/other">Other</a>
</body></html>"""


def test_the_tags_a_site_publishes_become_facts():
    assert read_facts(PAGE, "https://larkspur.example/") == CompanyFacts(
        name="Larkspur Health",
        about="Support software for clinics.",
        logo_url="https://larkspur.example/touch.png",
        industry="Health software",
        place="Leeds, United Kingdom",
        founded=2019,
        links=[
            SocialLink(kind="linkedin", url="https://www.linkedin.com/company/larkspur"),
            SocialLink(kind="x", url="https://x.com/larkspur"),
        ],
    )


def test_what_the_page_does_not_say_stays_empty():
    html = "<title>Acme - The bakery dashboard</title><script type='application/ld+json'>{bad"
    assert read_facts(html, "https://acme.example/") == CompanyFacts(name="Acme")


@pytest.mark.parametrize(
    "url",
    [
        "https://www.facebook.com/sharer/sharer.php?u=x",
        "https://www.linkedin.com/shareArticle?mini=true",
        "https://github.com/acme/widgets",
        "https://x.com",
        "javascript:alert(1)",
        "https://[bad",
        "https://evil.example/linkedin.com/in/ann",
        None,
    ],
)
def test_only_a_profile_page_is_a_social_link(url):
    assert social_link(url) is None


def _client(answers) -> httpx.AsyncClient:
    def handle(request: httpx.Request) -> httpx.Response:
        answer = answers.get(request.url.host)
        if answer is None:
            raise httpx.ConnectError("no such site")
        return answer

    return httpx.AsyncClient(transport=httpx.MockTransport(handle))


def _html(text: str, status: int = 200) -> httpx.Response:
    return httpx.Response(status, text=text, headers={"content-type": "text/html"})


async def test_companies_are_read_by_position_and_a_dead_site_costs_nothing():
    known = customer("Known", facts=CompanyFacts(name="Known"))
    group = customer("Group", kind="community")
    async with _client({"larkspur.example": _html(PAGE), "gone.example": _html("", 404)}) as http:
        found = await company_pages.read_companies(
            [known, group, customer("Dead"), customer("Gone"), customer("Larkspur")], client=http
        )
    assert {position: facts.name for position, facts in found.items()} == {4: "Larkspur Health"}


async def test_only_the_first_companies_are_read():
    async with _client({"a.example": _html(PAGE), "b.example": _html(PAGE)}) as http:
        found = await company_pages.read_companies(
            [customer("A"), customer("B")], client=http, policy=PagePolicy(max_companies=1)
        )
    assert list(found) == [0]


async def test_competitors_keep_their_places_with_or_without_facts():
    rivals = [
        Competitor(name="Gone", website="https://gone.example", about="Rival"),
        Competitor(name="Larkspur", website="https://larkspur.example", about="Rival"),
    ]
    async with _client({"larkspur.example": _html(PAGE)}) as http:
        read = await company_pages.read_competitors(rivals, client=http)
    assert [each.name for each in read] == ["Gone", "Larkspur"]
    assert read[0].facts is None
    assert read[1].facts is not None and read[1].facts.place == "Leeds, United Kingdom"


async def test_the_first_look_says_when_a_site_did_not_open():
    async with _client({"larkspur.example": _html(PAGE)}) as http:
        seen = await company_pages.look("https://larkspur.example/", http)
        gone = await company_pages.look("https://gone.example/", http)
    assert seen.status == "done" and seen.facts is not None
    assert gone.status == "unreachable" and gone.facts is None


def _match(**fields) -> ContactMatch:
    return ContactMatch(
        email=None,
        linkedin_url=None,
        headline="Runs support",
        photo_url="https://pictures.example/ann.png",
        profile_urls=["https://www.linkedin.com/in/ann"],
        **fields,
    )


def test_person_facts_come_only_from_a_match_at_the_same_company():
    here = email_finder._person_facts(_match(employer_domain="acme.example"), "acme.example")
    assert here is not None and here.links[0].kind == "linkedin"
    namesake = _match(employer_domain="other.example")
    assert email_finder._person_facts(namesake, "acme.example") is None
    assert email_finder._person_facts(_match(), "acme.example") is None


def _with_ann():
    ann = {"name": "Ann Lee", "source_url": "https://acme.example/team", "own_site": True}
    return customer("Acme", contact={"person": ann}, people=[ann, {**ann, "name": "Bo Diaz"}])


def test_the_same_answer_fills_the_person_in_both_places():
    facts = PersonFacts("Runs support", "Leeds", "https://pictures.example/ann.png")
    filled = after_answer(_with_ann(), Answer(person=facts))
    assert filled.contact.person is not None and filled.contact.person.place == "Leeds"
    assert [p.headline for p in filled.people] == ["Runs support", None]


def test_someone_who_opted_out_leaves_the_list_too():
    left = after_answer(_with_ann(), Answer(opted_out=True))
    assert left.contact.person is None and [p.name for p in left.people] == ["Bo Diaz"]
