"""The email trust ordering, pure."""

from __future__ import annotations

import pytest

from app.schemas.dossier import EmailStatus
from app.services.email_trust import (
    TRUST_ORDER,
    default_status,
    is_at_least_as_trustworthy,
    trust_rank,
)


def test_the_order_runs_from_published_down_to_bounced():
    assert [s.value for s in TRUST_ORDER] == [
        "published",
        "verified",
        "accept_all",
        "unverified",
        "guessed",
        "unknown",
        "bounced",
    ]
    ranks = [trust_rank(status) for status in TRUST_ORDER]
    assert ranks == sorted(ranks, reverse=True)
    assert len(set(ranks)) == len(ranks)


def test_every_status_is_ranked():
    assert {s for s in EmailStatus} == set(TRUST_ORDER)


@pytest.mark.parametrize(
    ("new", "current", "expected"),
    [
        ("published", "verified", True),
        ("verified", "verified", True),
        ("accept_all", "verified", False),
        ("unverified", "guessed", True),
        ("guessed", "unverified", False),
        ("verified", "bounced", True),
        ("bounced", "unknown", False),
        ("unknown", "bounced", True),
    ],
)
def test_a_new_address_must_be_at_least_as_trustworthy(new, current, expected):
    assert is_at_least_as_trustworthy(new, current) is expected


def test_no_status_ranks_as_unknown():
    assert trust_rank(None) == trust_rank("unknown")
    assert trust_rank("not-a-status") == trust_rank("unknown")


@pytest.mark.parametrize("source", ["company-site", "job-posting", "team-page"])
def test_an_address_from_the_companys_own_page_defaults_to_published(source):
    assert default_status("a@acme.com", source) is EmailStatus.published


@pytest.mark.parametrize("source", ["company-site+hunter", "linkedin-search", "hunter", None])
def test_any_other_source_defaults_to_unknown(source):
    assert default_status("a@acme.com", source) is EmailStatus.unknown


def test_no_address_has_no_status():
    assert default_status(None, "company-site") is None
    assert default_status("", "company-site") is None
