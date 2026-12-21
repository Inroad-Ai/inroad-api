"""Readiness rules: what counts, what it is worth, and when a search can run.
Pure: no database, no network."""

from __future__ import annotations

import pytest

from app.pipelines.job_seeker.core.readiness import (
    PORTFOLIO_AS_PROOF,
    Level,
    Links,
    Tier,
    assess,
)
from app.pipelines.state import ProfileSnapshot
from app.services.career_fields import BY_KEY, field_of


def _assess(profile: ProfileSnapshot, links: Links, *, years: float | None, certificates=()):
    return assess(
        profile, links, years=years, field=field_of(profile)[0], certificates=certificates
    )


FULL = ProfileSnapshot(
    target_roles=["Backend Engineer"],
    work_preference=["remote"],
    location="Lahore, Pakistan",
    skills=["Python", "Postgres", "Docker"],
    work_history=[{"title": "Engineer", "start_date": "2020", "end_date": "2024"}],
    projects=[{"name": "x"}],
    education=[{"institution": "u"}],
    summary="Backend engineer.",
    specialties=["Backend"],
)
ALL_LINKS = Links(
    github_url="https://github.com/a",
    linkedin_url="https://linkedin.com/in/a",
    portfolio_url="https://a.dev",
)


def test_without_a_field_no_field_only_fact_is_counted():
    result = _assess(ProfileSnapshot(target_roles=["Engineer"]), Links(), years=None)
    keys = {gap.key for gap in result.gaps}
    assert "field" in keys
    assert not keys & {"credentials", "specialty", "shifts", "github"}


def test_a_full_profile_scores_one_hundred_and_is_strong():
    result = _assess(FULL, ALL_LINKS, years=4.0)
    assert result.score == 100
    assert result.level is Level.strong
    assert result.ready_to_search
    assert result.gaps == ()


def test_an_empty_profile_is_not_ready_and_names_the_required_facts_first():
    result = _assess(ProfileSnapshot(), Links(), years=None)
    assert result.score == 0
    assert result.level is Level.not_ready
    assert not result.ready_to_search
    required = [g.key for g in result.gaps if g.tier is Tier.required]
    assert required == ["roles", "work_preference", "location"] or set(required) == {
        "roles",
        "work_preference",
        "location",
    }
    # Required gaps come before sharpening ones, those before the rest.
    tiers = [g.tier for g in result.gaps]
    assert tiers == sorted(tiers, key=["required", "sharpens", "strengthens"].index)


def test_roles_and_a_place_are_enough_to_search_but_only_basic():
    profile = ProfileSnapshot(
        target_roles=["Data Analyst"], work_preference=["onsite"], location="Dubai, UAE"
    )
    result = _assess(profile, Links(), years=None)
    assert result.ready_to_search
    assert result.level is Level.basic
    # 45 of the 95 points that apply (regions do not, for someone who stays).
    assert result.score == 47


def test_blank_roles_do_not_count():
    profile = ProfileSnapshot(
        target_roles=["  ", ""], work_preference=["remote"], location="Lahore"
    )
    result = _assess(profile, Links(), years=None)
    assert result.has_gap("roles")
    assert not result.ready_to_search


def test_remote_needs_a_location_but_relocation_alone_does_not():
    remote = ProfileSnapshot(target_roles=["QA"], work_preference=["remote"])
    assert _assess(remote, Links(), years=None).has_gap("location")

    relocating = ProfileSnapshot(
        target_roles=["QA"], work_preference=["relocation"], regions=["europe"]
    )
    result = _assess(relocating, Links(), years=None)
    assert not result.has_gap("location")
    assert result.ready_to_search


def test_relocation_needs_regions():
    profile = ProfileSnapshot(target_roles=["QA"], work_preference=["relocation"])
    result = _assess(profile, Links(), years=None)
    assert result.has_gap("regions")
    assert not result.ready_to_search


def test_regions_are_not_asked_of_someone_who_does_not_relocate():
    profile = ProfileSnapshot(target_roles=["QA"], work_preference=["remote"], location="Lahore")
    assert not _assess(profile, Links(), years=None).has_gap("regions")


@pytest.mark.parametrize(
    ("skills", "missing"), [([], 10), (["a"], 7), (["a", "b"], 3), (["a", "b", "c"], 0)]
)
def test_skills_earn_partial_credit_up_to_three(skills, missing):
    result = _assess(ProfileSnapshot(skills=skills), Links(), years=None)
    gap = next((g for g in result.gaps if g.key == "skills"), None)
    assert (gap.points if gap else 0) == missing


def test_years_known_earns_the_years_points():
    without = _assess(FULL, ALL_LINKS, years=None)
    assert without.score == 91
    assert [g.key for g in without.gaps] == ["years"]


def test_levels_change_at_sixty_and_eighty_five():
    levels = []
    for extra in (
        {},
        {"skills": ["a", "b", "c"]},
        {
            "skills": ["a", "b", "c"],
            "projects": [{"n": 1}],
            "summary": "s",
            "education": [{"i": 1}],
        },
    ):
        profile = ProfileSnapshot(
            target_roles=["R"], work_preference=["remote"], location="L", **extra
        )
        levels.append(_assess(profile, ALL_LINKS if extra.get("education") else Links(), years=3.0))
    assert [r.level for r in levels] == [Level.basic, Level.good, Level.strong]


def test_github_is_not_asked_of_someone_outside_technical_work():
    nurse = ProfileSnapshot(target_roles=["Registered Nurse"])
    asked = {gap.key for gap in _assess(nurse, Links(), years=None).gaps}
    assert "github" not in asked
    engineer = ProfileSnapshot(target_roles=["Backend Engineer"])
    assert "github" in {gap.key for gap in _assess(engineer, Links(), years=None).gaps}


def test_a_nurse_is_asked_for_a_licence_a_unit_and_shifts():
    nurse = ProfileSnapshot(
        target_roles=["ICU Nurse"], work_preference=["onsite"], location="Lahore"
    )
    gaps = {gap.key: gap for gap in _assess(nurse, Links(), years=3.0).gaps}
    assert gaps["credentials"].tier is Tier.sharpens
    assert "check it first" in gaps["credentials"].text
    assert {"specialty", "shifts"} <= set(gaps)
    licensed = nurse.model_copy(
        update={"specialties": ["ICU / Critical care"], "shifts": ["night"]}
    )
    licence = [{"name": "RN", "issuer": "PNC"}]
    assert not {"credentials", "specialty", "shifts"} & {
        gap.key for gap in _assess(licensed, Links(), years=3.0, certificates=licence).gaps
    }


@pytest.mark.parametrize(
    ("entry", "counts"),
    [
        ({"name": "Employee of the Month", "issuer": "Shifa Hospital"}, False),
        ({"name": "Excel for beginners", "issuer": "Coursera"}, False),
        ({"name": "BLS", "issuer": "AHA"}, True),
        ({"name": "Nursing licence", "issuer": None}, True),
        ({"name": "Registered Nurse", "issuer": "PNC"}, True),
    ],
)
def test_only_a_licence_like_certificate_counts_for_a_licensed_field(entry, counts):
    nurse = ProfileSnapshot(target_roles=["Staff Nurse"])
    gaps = {g.key for g in _assess(nurse, Links(), years=1.0, certificates=[entry]).gaps}
    assert ("credentials" not in gaps) is counts


def test_a_licence_is_not_expected_where_the_work_needs_none():
    for role in ("Product Designer", "Marketing Manager", "Backend Engineer"):
        gaps = {
            gap.key
            for gap in _assess(ProfileSnapshot(target_roles=[role]), Links(), years=1.0).gaps
        }
        assert "credentials" not in gaps, role


def test_for_a_designer_the_portfolio_is_proof_not_a_nice_to_have():
    designer = ProfileSnapshot(target_roles=["Product Designer"])
    portfolio = next(g for g in _assess(designer, Links(), years=2.0).gaps if g.key == "portfolio")
    assert portfolio.tier is Tier.sharpens
    assert portfolio.points == PORTFOLIO_AS_PROOF
    nurse = ProfileSnapshot(target_roles=["Registered Nurse"])
    other = next(g for g in _assess(nurse, Links(), years=2.0).gaps if g.key == "portfolio")
    assert other.tier is Tier.strengthens


def test_a_picked_field_wins_over_the_titles():
    profile = ProfileSnapshot(target_roles=["Engineer"], career_field="civil_engineering")
    field, chosen = field_of(profile)
    assert field is BY_KEY["civil_engineering"] and chosen
    # An unknown key, say from an older list, falls back to detection.
    stale = profile.model_copy(update={"career_field": "astrology"})
    assert field_of(stale) == (None, False)


def test_the_field_is_read_from_past_titles_then_the_summary():
    by_history = ProfileSnapshot(work_history=[{"title": "Staff Nurse"}])
    assert field_of(by_history)[0] is BY_KEY["nursing"]
    by_summary = ProfileSnapshot(summary="I am a site engineer on highway projects.")
    assert field_of(by_summary)[0] is BY_KEY["civil_engineering"]
    roles_first = ProfileSnapshot(
        target_roles=["Product Designer"], work_history=[{"title": "Backend Engineer"}]
    )
    assert field_of(roles_first)[0] is BY_KEY["design"]
