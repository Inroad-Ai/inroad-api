"""People at the company's office in another country are not picked for a job here."""

import pytest

from app.schemas.dossier import Person
from app.services import other_office


def _names(url, *, title="Finance Director", place="London, United Kingdom", workplace=None):
    person = Person(
        name="Ada Lovelace",
        role_category="executive",
        title=title,
        source="company-site",
        source_url=url,
    )
    return other_office.names([person], domain="acme.org", place=place, workplace=workplace)


def test_someone_on_another_countrys_page_is_left_out():
    assert _names("https://www.acme.org/bd/our-people") == {"Ada Lovelace"}
    assert _names("https://www.acme.org/uk/team", place="Berlin, Germany") == {"Ada Lovelace"}


@pytest.mark.parametrize(
    ("url", "values"),
    [
        ("https://www.acme.org/uk/our-people", {}),
        ("https://www.acme.org/our-people", {}),
        ("https://www.acme.org/de/team", {}),
        ("https://elsewhere.example/bd/our-people", {}),
        ("https://www.acme.org/bd/our-people", {"workplace": "remote"}),
        ("https://www.acme.org/bd/our-people", {"place": "Worldwide"}),
        ("https://www.acme.org/bd/our-people", {"place": None}),
        ("https://www.acme.org/bd/our-people", {"title": "Founder and CEO"}),
        (None, {}),
    ],
)
def test_nobody_is_left_out_on_a_guess(url, values):
    assert _names(url, **values) == frozenset()
