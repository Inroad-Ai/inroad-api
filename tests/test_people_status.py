"""people_status: why a company shows no people, mapped from collection
outcomes and sourcing's coverage. Pure mapping, plus the company page's
fallback for research stored before the status was recorded."""

from __future__ import annotations

import pytest

from app.schemas.dossier import CompanyDossier, PeopleResult, PeopleState, Person, PersonRole
from app.services.people_status import (
    PEOPLE_SUPPRESSED_REASON,
    people_status,
    status_for_company,
)


def test_people_listed_is_found():
    status = people_status(people=3, attempts=["succeeded"])
    assert status.state is PeopleState.found


@pytest.mark.parametrize("attempts", [["succeeded"], ["partial"], ["failed", "succeeded"]])
def test_pages_read_with_nobody_listed_is_none_listed(attempts):
    assert people_status(people=0, attempts=attempts).state is PeopleState.none_listed


def test_a_partial_read_says_some_pages_failed():
    status = people_status(people=0, attempts=["partial"])
    assert status.reason == "no one is named on the pages read; some pages could not be read"


def test_no_candidate_page_is_no_page():
    status = people_status(people=0, attempts=["no_sources"])
    assert status.state is PeopleState.no_page
    assert status.reason == "no team page was found"


def test_the_reasons_are_plain_sentences():
    assert people_status(people=1).reason == "1 person listed"
    assert people_status(people=3).reason == "3 people listed"
    assert people_status(people=0, attempts=["succeeded"]).reason == (
        "no one is named on the pages read"
    )


def test_an_attempt_that_could_not_look_is_failed():
    assert people_status(people=0, attempts=["failed"]).state is PeopleState.failed


def test_a_collection_error_is_failed_with_its_reason():
    status = people_status(people=0, error="people collection failed (TimeoutError)")
    assert (status.state, status.reason) == (
        PeopleState.failed,
        "people collection failed (TimeoutError)",
    )


def test_a_suppressed_domain_is_suppressed():
    status = people_status(people=0, not_collected=PEOPLE_SUPPRESSED_REASON)
    assert status.state is PeopleState.suppressed


def test_collection_off_is_not_collected():
    status = people_status(people=0, not_collected="people collection is turned off")
    assert status.state is PeopleState.not_collected


@pytest.mark.parametrize("attempts", [[], [None], ["disabled"]])
def test_no_recorded_attempt_is_not_collected(attempts):
    assert people_status(people=0, attempts=attempts).state is PeopleState.not_collected


def test_a_disabled_provider_says_it_is_turned_off():
    assert "turned off" in people_status(people=0, attempts=["disabled"]).reason


def _dossier(**fields) -> CompanyDossier:
    return CompanyDossier(domain="acme.com", **fields)


def test_no_research_means_no_status():
    assert status_for_company(None, 0) is None


def test_people_stored_for_the_company_are_found_whatever_the_research_said():
    dossier = _dossier(not_collected={"people": "no team or leadership page listing people"})
    assert status_for_company(dossier, 2).state is PeopleState.found


def test_the_recorded_status_is_used():
    dossier = _dossier(people_status=people_status(people=0, attempts=["no_sources"]))
    assert status_for_company(dossier, 0).state is PeopleState.no_page


def test_research_stored_before_the_status_derives_it_from_its_notes():
    failed = _dossier(errors={"people": "people collection failed (x)"})
    suppressed = _dossier(not_collected={"people": PEOPLE_SUPPRESSED_REASON})
    nothing = _dossier(people=PeopleResult(people=[]))

    assert status_for_company(failed, 0).state is PeopleState.failed
    assert status_for_company(suppressed, 0).state is PeopleState.suppressed
    assert status_for_company(nothing, 0).state is PeopleState.not_collected


def test_a_person_in_old_research_does_not_matter_without_a_stored_row():
    dossier = _dossier(
        people=PeopleResult(
            people=[Person(name="A", role_category=PersonRole.founder, source="company-site")]
        )
    )
    assert status_for_company(dossier, 0).state is PeopleState.not_collected
