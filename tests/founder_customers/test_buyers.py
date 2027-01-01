"""Step 7, inroad-api's half: who to write to at the best customers. Sourcing's
people API is faked; nothing here reaches the network."""

from __future__ import annotations

import asyncio
from uuid import uuid4

import pytest

from app.pipelines.founder_customers.schemas.founder import (
    Customer,
    FounderProfile,
    FounderResultBody,
)
from app.pipelines.founder_customers.services import buyers
from app.pipelines.founder_customers.services.buyer_match import (
    BUYER,
    LEADER,
    SAME_TEAM,
    best_buyer,
    fit_of,
)
from app.pipelines.founder_customers.services.buyers import BuyerPolicy, add_buyers, own_domain
from app.schemas.sourcing import SourcingPeopleList, SourcingPerson
from app.services.sourcing_client import (
    SourcingConflict,
    SourcingDisabled,
    SourcingUnavailable,
)
from tests.founder_customers.test_runs import PROFILE

TITLES = ["Head of Platform", "CTO"]


def person(name: str, title: str, seniority: str | None = None, kind="staff", **channels):
    page = {"page_url": "https://acme.example/team"}
    return SourcingPerson.model_validate(
        {
            "id": str(uuid4()),
            "display_name": name,
            "affiliations": [
                {
                    "kind": kind,
                    "roles": [{"title": title, "seniority": seniority, "evidence": [page]}],
                }
            ],
            "channels": [{"kind": k, "value": v} for k, v in channels.items()],
        }
    )


def customer(name: str, rank: int = 1, **values) -> Customer:
    contact = {"route": "none", "people_found": True, **values.pop("contact", {})}
    return Customer.model_validate(
        {
            "kind": "company",
            "name": name,
            "url": f"https://www.{name.lower()}.example/",
            "customer_type": "moving-to-containers",
            "why": "Runs Docker.",
            "proof": [],
            "rank": rank,
            "contact": contact,
            **values,
        }
    )


def result(*customers: Customer) -> FounderResultBody:
    return FounderResultBody.model_validate({"customers": [c.model_dump() for c in customers]})


class FakePeople:
    """Sourcing's people API: what each domain lists, or how it refuses."""

    def __init__(self, people=None, *, errors=None, inboxes=()):
        self.people, self.errors, self.inboxes = people or {}, errors or {}, inboxes
        self.read: list[str] = []

    async def list_people(self, domain: str, limit: int = 50) -> SourcingPeopleList:
        self.read.append(domain)
        if error := self.errors.get(domain):
            raise error
        return SourcingPeopleList.model_validate(
            {
                "domain": domain,
                "people": [p.model_dump() for p in self.people.get(domain, [])],
                "company_channels": [{"kind": "email", "value": v} for v in self.inboxes],
            }
        )

    async def submit_people(self, domain: str, request_id: str):
        raise AssertionError("the customer search already collected people")


async def run(client, found: FounderResultBody, **policy) -> FounderResultBody:
    return await add_buyers(
        client,
        found,
        FounderProfile.model_validate(PROFILE),
        policy=BuyerPolicy(**policy),
    )


@pytest.mark.parametrize(
    ("title", "seniority", "fit"),
    [
        ("Head of Platform", "head_or_director", (BUYER, 0)),
        ("Chief Technology Officer", "c_level", (BUYER, 1)),
        ("Co-founder & CTO", "founder", (BUYER, 1)),
        ("VP Engineering", "vp", (SAME_TEAM, 0)),
        ("VP, Engineering", "vp", (SAME_TEAM, 0)),
        ("Chief Communications Officer, Honor Technology", "c_level", (0, 0)),
        ("Chief Business Development Officer", "c_level", (0, 0)),
        ("CEO, Platform Technology Inc", "c_level", (LEADER, 0)),
        ("Owner", "unknown", (LEADER, 0)),
        ("CEO", "c_level", (LEADER, 0)),
        ("Platform Engineer", "individual", (0, 0)),
        ("Head of Marketing", "head_or_director", (0, 0)),
    ],
)
def test_a_title_fits_the_buyer_the_same_team_or_the_boss(title, seniority, fit):
    assert fit_of(title, seniority, TITLES) == fit


def test_a_condition_is_not_part_of_the_buyer_title():
    titles = ["CTO", "CEO if under 30 people"]
    assert fit_of("CEO & Co-Founder", "founder", titles) == (BUYER, 1)
    assert fit_of("Head of People", "head_or_director", titles) == (0, 0)
    assert fit_of("Managing Director", "head_or_director", titles) == (LEADER, 0)


def test_the_closest_title_wins_and_the_board_never_buys():
    people = [
        person("Ann Lee", "CEO", "c_level", email="ann@acme.example"),
        person("Bo Chen", "Head of Platform", "head_or_director", kind="board"),
        person("Cy Diaz", "CTO", "c_level"),
    ]
    found = best_buyer(people, TITLES, [])
    assert found is not None and (found.name, found.title) == ("Cy Diaz", "CTO")
    assert found.source_url == "https://acme.example/team"
    assert best_buyer(people[1:2], TITLES, []) is None


async def test_a_buyer_is_named_with_the_best_route_to_them():
    client = FakePeople(
        {
            "mail.example": [person("Ann", "CTO", "c_level", email="ann@mail.example")],
            "link.example": [
                person("Bo", "CTO", "c_level", profile_link="https://linkedin.com/in/bo")
            ],
            "name.example": [person("Cy", "CTO", "c_level")],
        }
    )
    form = {"route": "contact_form", "link": "https://name.example/contact"}

    saved = await run(
        client, result(customer("Mail"), customer("Link"), customer("Name", contact=form))
    )

    mail, link, name = (c.contact for c in saved.customers)
    assert (mail.route, mail.email.value, mail.email.status) == (
        "email",
        "ann@mail.example",
        "not_checked",
    )
    assert (link.route, link.link) == ("profile", "https://linkedin.com/in/bo")
    # Only a name: it goes with the contact page already found.
    assert (name.route, name.link, name.person.name) == ("contact_form", form["link"], "Cy")
    assert name.person.own_site and saved.notes == []


async def test_a_general_inbox_is_used_but_never_careers_or_press():
    client = FakePeople(inboxes=["careers@acme.example", "info@acme.example"])
    [saved] = (await run(client, result(customer("Acme")))).customers
    assert saved.contact.email.value == "info@acme.example" and saved.contact.email.shared_inbox
    client = FakePeople(inboxes=["careers@acme.example"])
    [saved] = (await run(client, result(customer("Acme")))).customers
    assert saved.contact.route == "none"


async def test_the_person_the_search_chose_is_used_even_when_the_rules_prefer_another():
    boss, chosen = person("Ann", "CTO", "c_level"), person("Bo", "VP Engineering", "vp")
    client = FakePeople({"acme.example": [boss, chosen]})
    contact = {"buyer_id": str(chosen.id)}

    [saved] = (await run(client, result(customer("Acme", contact=contact)))).customers

    assert saved.contact.person.name == "Bo"
    assert saved.contact.buyer_id == chosen.id


async def test_a_person_with_another_employer_in_the_title_is_never_written_to():
    quoted, here = person("Ann", "CTO, Globex", "c_level"), person("Bo", "CTO at Acme", "c_level")
    client = FakePeople({"acme.example": [quoted, here]})
    contact = {"buyer_id": str(quoted.id)}

    [saved] = (await run(client, result(customer("Acme", contact=contact)))).customers

    assert saved.contact.person.name == "Bo"
    assert [each.name for each in saved.people] == ["Bo"]


async def test_when_the_chosen_person_is_gone_the_rules_choose():
    client = FakePeople({"acme.example": [person("Ann", "CTO", "c_level")]})
    contact = {"buyer_id": str(uuid4())}

    [saved] = (await run(client, result(customer("Acme", contact=contact)))).customers

    assert saved.contact.person.name == "Ann"


async def test_a_customer_with_no_people_found_is_not_read_and_starts_no_run():
    client = FakePeople()
    nobody = customer("Nobody", contact={"people_found": False})

    await run(client, result(nobody, customer("Somebody")))

    assert client.read == ["somebody.example"]


async def test_a_result_saved_before_people_were_chosen_still_opens():
    old = {"route": "none"}
    saved = Customer.model_validate(
        {
            "kind": "company", "name": "Old", "customer_type": "t", "why": "w",
            "proof": [], "rank": 1, "contact": old,
        }
    )  # fmt: skip
    assert saved.contact.buyer_id is None and saved.contact.people_found is False
    assert saved.found_with == []


async def test_only_the_best_customers_with_their_own_site_are_looked_up():
    client = FakePeople()
    group = customer("Group", kind="community")
    await run(client, result(group, customer("A"), customer("B"), customer("C")), max_customers=2)
    assert sorted(client.read) == ["a.example", "b.example"]


@pytest.mark.parametrize(
    "url", [None, "https://github.com/acme", "https://www.facebook.com/cafe", "not a url"]
)
def test_a_page_on_someone_elses_site_is_not_the_customers(url):
    assert own_domain(customer("Acme", url=url)) is None


async def test_failures_keep_every_customer_and_are_counted():
    client = FakePeople(
        {"good.example": [person("Ann", "CTO", "c_level")]},
        errors={
            "down.example": SourcingUnavailable("quota_exceeded"),
            "optout.example": SourcingConflict("domain_suppressed"),
        },
    )
    saved = await run(client, result(customer("Down"), customer("Optout"), customer("Good")))
    assert [c.name for c in saved.customers] == ["Down", "Optout", "Good"]
    assert saved.customers[2].contact.person.name == "Ann"
    # The company that opted out gave an answer; only the other one failed.
    assert saved.notes == [buyers.SOME_FAILED_NOTE.format(count=1)]


async def test_turned_off_is_said_once_and_not_asked_again():
    errors = {f"{n}.example": SourcingDisabled("off") for n in "abc"}
    client = FakePeople(errors=errors)
    saved = await run(client, result(customer("A"), customer("B"), customer("C")), at_once=1)
    assert saved.notes == [buyers.TURNED_OFF_NOTE] and client.read == ["a.example"]


async def test_the_time_limit_keeps_what_was_found():
    class Slow(FakePeople):
        async def list_people(self, domain, limit=50):
            if domain == "slow.example":
                await asyncio.sleep(30)
            return await super().list_people(domain, limit)

    client = Slow({"fast.example": [person("Ann", "CTO", "c_level")]})
    saved = await run(client, result(customer("Slow"), customer("Fast")), total_seconds=0.3)
    assert saved.customers[1].contact.person.name == "Ann"
    assert saved.notes == [buyers.SOME_FAILED_NOTE.format(count=1)]


def test_the_over_the_limit_count_survives_and_old_results_default_to_zero():
    from app.pipelines.founder_customers.schemas.founder import Removed

    assert Removed.model_validate({"over_the_limit": 13}).over_the_limit == 13
    assert Removed.model_validate({"not_a_fit": 2}).over_the_limit == 0
