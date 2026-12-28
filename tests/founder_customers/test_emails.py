"""Step 8: emails through the founder's own accounts. The shared Hunter and
Apollo connectors run for real against a fake network."""

from __future__ import annotations

import json
import logging
from uuid import uuid4

import httpx
import pytest

from app.core.errors import AppError
from app.pipelines.founder_customers.graph import find_emails as node
from app.pipelines.founder_customers.graph.state import FounderCustomersState
from app.pipelines.founder_customers.schemas.founder import FounderProfile
from app.pipelines.founder_customers.services import email_finder, emails
from app.pipelines.founder_customers.services.emails import EmailPolicy, add_emails
from app.services.connectors import enrichment_budget
from tests.founder_customers.test_buyers import customer, result
from tests.founder_customers.test_runs import PROFILE
from tests.helpers import make_user

BOTH = {"apollo": "apollo-token", "hunter": "hunter-key"}
PERSON = {
    "name": "Ana Ruiz",
    "title": "CTO",
    "source_url": "https://acme.example",
    "own_site": True,
}
FORM = {"route": "contact_form", "link": "https://acme.example/contact", "person": PERSON}
INBOX = {"value": "info@acme.example", "status": "not_checked", "shared_inbox": True}


def named(name: str = "Acme", **contact):
    return customer(name, contact={**FORM, **contact})


def hunter_says(email=None, status="valid"):
    return httpx.Response(200, json={"data": {"email": email, "verification": {"status": status}}})


def apollo_says(email=None, status="verified", **person):
    return httpx.Response(200, json={"person": {"email": email, "email_status": status, **person}})


class Network:
    def __init__(self, apollo=None, hunter=None):
        self.answers = {"api.apollo.io": apollo, "api.hunter.io": hunter}
        self.asked: list[str] = []
        self.lookups = 0

    def __call__(self, request: httpx.Request) -> httpx.Response:
        provider = "hunter" if "hunter" in request.url.host else "apollo"
        self.asked.append(provider)
        answer = self.answers[request.url.host]
        if isinstance(answer, Exception):
            raise answer
        return answer if answer is not None else httpx.Response(200, json={})

    async def count(self) -> None:
        self.lookups += 1


@pytest.fixture(autouse=True)
def forget_misses():
    email_finder._misses.clear()
    yield
    email_finder._misses.clear()


@pytest.fixture
def online(monkeypatch):
    def connect(**answers) -> Network:
        network = Network(**answers)
        client = httpx.AsyncClient(transport=httpx.MockTransport(network))
        monkeypatch.setattr(email_finder, "get_client", lambda: client)
        return network

    return connect


async def look_up(network: Network, *customers, credentials=BOTH, **policy):
    return await add_emails(
        result(*customers),
        credentials=credentials,
        before_lookup=network.count,
        policy=EmailPolicy(**policy),
    )


async def test_a_verified_address_ends_the_search(online):
    network = online(apollo=apollo_says("ana@acme.example"))
    found = await look_up(network, named())
    contact = found.customers[0].contact
    assert (contact.route, contact.email.value) == ("email", "ana@acme.example")
    assert (contact.email.status, contact.email.found_by) == ("verified", "apollo")
    assert contact.link == FORM["link"]
    assert network.asked == ["apollo"] and network.lookups == 1


@pytest.mark.parametrize(
    "apollo",
    [
        apollo_says(None, linkedin_url="https://linkedin.com/in/ana"),
        apollo_says("ana@acme.example", status="guessed"),
        apollo_says("email_not_unlocked@acme.example"),
        apollo_says("ana@gmail.com"),
        httpx.Response(500),
        httpx.ConnectError("down"),
    ],
)
async def test_hunter_is_asked_when_apollo_has_nothing_certain(online, apollo):
    network = online(apollo=apollo, hunter=hunter_says("ana.ruiz@acme.example"))
    found = await look_up(network, named())
    email = found.customers[0].contact.email
    assert (email.value, email.status, email.found_by) == (
        "ana.ruiz@acme.example",
        "verified",
        "hunter",
    )
    assert network.asked == ["apollo", "hunter"]
    assert found.notes == []


async def test_an_address_that_may_bounce_is_called_risky(online):
    network = online(hunter=hunter_says("ana@acme.example", status="accept_all"))
    found = await look_up(network, named())
    assert found.customers[0].contact.email.status == "risky"


async def test_an_address_at_another_company_is_never_verified(online):
    network = online(hunter=hunter_says("ana@oldjob.example"))
    found = await look_up(network, named(), credentials={"hunter": "k"})
    assert found.customers[0].contact.email.status == "risky"


async def test_the_published_inbox_beats_a_risky_address_but_not_a_verified_one(online):
    with_inbox = named(route="email", email=INBOX)
    risky = online(hunter=hunter_says("ana@acme.example", status="unknown"))
    found = await look_up(risky, with_inbox)
    assert found.customers[0].contact.email.value == "info@acme.example"
    good = online(hunter=hunter_says("ana@acme.example"))
    found = await look_up(good, with_inbox)
    assert found.customers[0].contact.email.value == "ana@acme.example"
    assert found.customers[0].contact.email.shared_inbox is False


async def test_nobody_knowing_keeps_the_route_and_is_remembered(online):
    network = online()
    found = await look_up(network, named())
    contact = found.customers[0].contact
    assert (contact.route, contact.email.status, contact.email.value) == (
        "contact_form",
        "not_found",
        None,
    )
    again = await look_up(network, named())
    assert again.customers[0].contact.email.status == "not_found"
    assert network.lookups == 2


async def test_people_without_a_site_or_with_their_own_address_are_not_looked_up(online):
    network = online()
    own = named(route="email", email={"value": "ana@acme.example", "status": "not_checked"})
    nobody = customer("Beta", contact={"route": "contact_form", "link": "https://beta.example/c"})
    no_site = customer("Gamma", url=None, contact={**FORM})
    found = await look_up(network, own, nobody, no_site)
    assert network.asked == [] and found.notes == []
    assert [c.contact for c in found.customers] == [c.contact for c in (own, nobody, no_site)]


async def test_without_an_account_nobody_is_asked_and_a_note_says_so(online):
    network = online()
    found = await look_up(network, named(), credentials={"prospeo": "k"})
    assert network.asked == [] and found.notes == [emails.NOT_CONNECTED_NOTE]
    assert found.customers[0].contact.email is None


@pytest.mark.parametrize("code", [401, 403, 429])
async def test_an_account_that_refuses_is_asked_once(online, code):
    network = online(hunter=httpx.Response(code, json={"errors": []}))
    found = await look_up(network, named("Acme"), named("Beta"), credentials={"hunter": "k"})
    assert network.asked == ["hunter"]
    assert len(found.notes) == 1 and found.notes[0].startswith("Hunter refused")
    assert all(c.contact.email is None for c in found.customers)


async def test_a_bad_name_is_a_miss_not_a_broken_account(online):
    network = online(hunter=httpx.Response(400, json={"errors": [{"code": "invalid_full_name"}]}))
    found = await look_up(network, named("Acme"), named("Beta"), credentials={"hunter": "k"})
    assert network.asked == ["hunter", "hunter"] and found.notes == []


async def test_a_person_who_opted_out_is_not_named(online):
    network = online(hunter=httpx.Response(451, json={"errors": [{"code": "claimed_email"}]}))
    profile = named("Beta", route="profile", link="https://linkedin.com/in/ana")
    found = await look_up(network, named("Acme"), profile)
    form, other = (c.contact for c in found.customers)
    assert (form.person, form.route, form.link) == (None, "contact_form", FORM["link"])
    assert (other.person, other.route, other.link) == (None, "none", None)


async def test_the_monthly_cap_stops_the_step_and_keeps_what_was_found(online):
    network = online(hunter=hunter_says("ana@acme.example"))

    async def one_only() -> None:
        if network.asked:
            raise AppError("enrichment_cap_reached", "used up", status_code=429)

    found = await add_emails(
        result(named("Acme"), named("Beta")),
        credentials={"hunter": "k"},
        before_lookup=one_only,
    )
    assert found.customers[0].contact.email.status == "verified"
    assert found.customers[1].contact.email is None
    assert found.notes == [emails.CAP_NOTE]


async def test_out_of_time_keeps_the_customers_and_says_so(online):
    network = online()
    found = await look_up(network, named(), total_seconds=0)
    assert network.asked == [] and found.notes == [emails.SOME_MISSED_NOTE]


async def test_keys_and_names_never_reach_the_log(online, caplog):
    network = online(apollo=httpx.Response(500), hunter=httpx.Response(401))
    with caplog.at_level(logging.WARNING, logger="app.pipelines"):
        await look_up(network, named())
    assert "401" in caplog.text
    for secret in ("hunter-key", "apollo-token", "Ana", "acme"):
        assert secret not in caplog.text


async def test_the_node_uses_the_founders_accounts_and_counts_lookups(
    db_session, online, monkeypatch
):
    network = online(hunter=hunter_says("ana@acme.example"))
    user = await make_user(db_session, "emails@example.com")
    spent = []

    async def credentials(_db, *, user_id):
        assert user_id == user
        return {"hunter": "k"}

    async def spend(_db, *, user_id):
        spent.append(user_id)

    monkeypatch.setattr(node.enrichment, "resolve_credentials", credentials)
    monkeypatch.setattr(enrichment_budget, "spend_lookup", spend)
    state = FounderCustomersState.model_construct(
        db=db_session, user_id=user, profile=FounderProfile.model_validate(PROFILE),
        pipeline_run_id=uuid4(),
        result=result(named()),
    )  # fmt: skip
    out = await node.find_emails.__wrapped__(state)
    assert out["result"].customers[0].contact.email.value == "ana@acme.example"
    assert spent == [user] and network.asked == ["hunter"]
    json.dumps(out["result"].model_dump(mode="json"))
