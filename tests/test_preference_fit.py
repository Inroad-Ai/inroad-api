"""What ratings rule out and bring forward (services/preference_fit.py). Pure."""

from __future__ import annotations

import uuid

from app.schemas.sourcing import SourcingDiscoveredPosting
from app.services.preference_fit import Learned, RoleRules, Taught, facts


def _role(title: str, *, skills=(), country=None, workplace="remote"):
    return facts(
        SourcingDiscoveredPosting(
            title=title,
            url="https://b/1",
            skills=list(skills),
            country=country,
            workplace_type=workplace,
        )
    )


def test_a_role_is_described_by_family_level_and_place():
    role = _role("Senior Backend Engineer", skills=["Python"], country="de", workplace="onsite")

    assert (role.family, role.level, role.country, role.workplace) == (
        "backend",
        "senior",
        "DE",
        "onsite",
    )


def test_learned_preferences_come_from_what_rating_syncs_keeps():
    learned = Learned.from_preferences(
        {
            "avoid_skills": [{"value": "PHP", "evidence": 3}],
            "prefer_families": [{"value": "backend", "evidence": 2}],
            "level_shift": -1,
        }
    )

    assert learned.rules_out(_role("PHP Developer"))
    assert learned.rules_out(_role("Senior Backend Engineer"))
    assert not learned.rules_out(_role("Backend Engineer", skills=["Python"]))
    assert learned.adjust(_role("Backend Engineer")).points > 0


def test_an_avoided_skill_the_posting_only_lists_moves_it_down_not_out():
    learned = Learned(avoid_skills=frozenset({"kubernetes"}))
    listed = _role("Software Engineer", skills=["Go", "Kubernetes"])

    assert not learned.rules_out(listed)
    assert learned.adjust(listed).points < 0
    assert learned.adjust(listed).reason == "Asks for Kubernetes, which you passed on"


def test_nothing_learned_rules_nothing_out():
    assert Learned.from_preferences(None) == Learned()
    assert not Learned().rules_out(_role("Staff PHP Engineer", skills=["PHP"]))


def test_a_passed_role_is_hidden_and_a_liked_one_stays_whatever_was_learned():
    learned = Learned(avoid_families=frozenset({"backend"}))
    rules = RoleRules(learned=learned, passed=frozenset({"a"}), liked=frozenset({"b"}))
    backend = _role("Backend Engineer")

    assert not rules.shows("a", _role("Frontend Engineer"))
    assert rules.shows("b", backend)
    assert not rules.shows("c", backend)
    assert rules.adjust("b", backend).points > rules.adjust("c", backend).points


def test_rules_are_per_company():
    here, there = uuid.uuid4(), uuid.uuid4()
    taught = Taught(passed_roles=frozenset({(here, "k")}), passed_companies=frozenset({there}))

    assert taught.at(here).passed == {"k"}
    assert taught.at(there).passed == frozenset()
    assert taught.passed_on(there) and not taught.passed_on(here)
