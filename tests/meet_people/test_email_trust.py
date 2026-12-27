"""Whose address is trusted: a GitHub email is only as good as its match to the
person's organization, and a name in a quote is a whole, full name."""

from __future__ import annotations

import asyncio
from collections import Counter

import pytest

from app.outreach_auto.rules import TRUSTED_ADDRESSES
from app.pipelines.meet_people.schemas.meet import Candidate
from app.pipelines.meet_people.schemas.sourcing import SourcingPeopleSearch
from app.pipelines.meet_people.services import emails, gates, people_search
from app.schemas.dossier import EmailStatus
from app.services.connectors import enrichment
from app.services.connectors.contact_match import ContactMatch
from app.utils.email_domain import email_matches_domain
from tests.meet_people.fakes import NOW, person


@pytest.mark.parametrize(
    ("email", "domain", "expected"),
    [
        ("ayesha@payfast.pk", "payfast.pk", True),
        ("Ayesha@PayFast.PK", "payfast.pk", True),
        ("ayesha@mail.payfast.pk", "payfast.pk", True),
        ("ayesha@payfast.pk", "www.payfast.pk", True),
        ("ayesha@acme.co.uk", "acme.co.uk", True),
        ("ayesha@other.co.uk", "acme.co.uk", False),
        ("ayesha@payfast.com", "payfast.pk", False),
        ("ayesha@notpayfast.pk", "payfast.pk", False),
        ("ayesha@gmail.com", "payfast.pk", False),
        ("ayesha@gmail.com", "gmail.com", False),
        ("ayesha@proton.me", "proton.me", False),
        ("ayesha@payfast.pk", None, False),
        ("not-an-email", "payfast.pk", False),
    ],
)
def test_an_email_matches_only_its_own_organization(email, domain, expected):
    assert email_matches_domain(email, domain) is expected


def _search(**extra) -> SourcingPeopleSearch:
    found = person("Ayesha Khan", **extra)
    return SourcingPeopleSearch.model_validate(
        {
            "id": "1",
            "request_id": "r",
            "status": "completed",
            "created_at": NOW,
            "people": [found],
        }
    )


def test_a_github_email_at_the_persons_organization_is_published():
    [found] = people_search.candidates(_search(email="ayesha@payfast.pk"))

    assert (found.email_status, found.email_provider) == ("published", "github")


@pytest.mark.parametrize("email", ["ayesha.khan@gmail.com", "a@elsewhere.io"])
def test_a_github_email_elsewhere_is_never_trusted_for_sending(email):
    [found] = people_search.candidates(_search(email=email))

    assert found.email_status not in TRUSTED_ADDRESSES
    assert found.email_status == "unverified"
    assert found.email_provider == "github"


def test_a_github_email_without_an_organization_domain_is_not_trusted():
    [found] = people_search.candidates(_search(email="ayesha@payfast.pk", org_domain=None))

    assert found.email_status not in TRUSTED_ADDRESSES


def test_no_email_means_no_status():
    [found] = people_search.candidates(_search())

    assert (found.email, found.email_status, found.email_provider) == (None, None, None)


@pytest.mark.parametrize(
    ("name", "quote", "expected"),
    [
        ("Ayesha Khan", "Ayesha Khan is a PM", True),
        ("Ayesha Khan", "met ayesha khan at the event", True),
        ("Ayesha Khan", "Ayesha  Khan\nleads payments", True),
        ("Sam", "Sam works at Samsung", False),
        ("Sam Lee", "Samsung Lee is a PM", False),
        ("Ayesha Khan", "Ayesha Khanna is a PM", False),
        ("Ayesha Khan", "Mayesha Khan is a PM", False),
        ("Ayesha Khan", "Khan, Ayesha", False),
    ],
)
def test_a_name_must_appear_whole_with_at_least_two_words(name, quote, expected):
    assert gates.names_person(name, quote) is expected


def test_a_first_name_alone_does_not_make_a_candidate():
    only_first = person("Sam", org="Samsung", domain="samsung.com")
    only_first["sources"][0]["quote"] = "Samsung announced new phones."
    search = SourcingPeopleSearch.model_validate(
        {
            "id": "1",
            "request_id": "r",
            "status": "completed",
            "created_at": NOW,
            "people": [only_first],
        }
    )

    assert people_search.candidates(search) == []


def _lookup(monkeypatch, email: str, status: EmailStatus | None) -> None:
    async def waterfall(credentials, **kwargs):
        return ContactMatch(email=email, linkedin_url=None, email_status=status), "hunter"

    monkeypatch.setattr(enrichment, "waterfall", waterfall)


async def _enrich(person_: Candidate) -> Candidate:
    async def before() -> None:
        return None

    [out] = await emails.add_emails(
        [person_], credentials={"hunter": "k"}, before_lookup=before, removed=Counter(), notes=[]
    )
    return out


def _candidate() -> Candidate:
    return Candidate(name="Ayesha Khan", org="Payfast", org_domain="payfast.pk")


@pytest.mark.parametrize("status", [EmailStatus.verified, EmailStatus.published])
def test_an_enriched_email_at_another_domain_is_not_marked_verified(monkeypatch, status):
    _lookup(monkeypatch, "ayesha@elsewhere.io", status)

    out = asyncio.run(_enrich(_candidate()))

    assert out.email == "ayesha@elsewhere.io"
    assert out.email_status == "unverified"


def test_an_enriched_email_at_the_organization_keeps_its_status(monkeypatch):
    _lookup(monkeypatch, "ayesha@payfast.pk", EmailStatus.verified)

    assert asyncio.run(_enrich(_candidate())).email_status == "verified"


def test_an_enriched_status_already_below_verified_is_left_alone(monkeypatch):
    _lookup(monkeypatch, "ayesha@elsewhere.io", EmailStatus.guessed)

    assert asyncio.run(_enrich(_candidate())).email_status == "guessed"
