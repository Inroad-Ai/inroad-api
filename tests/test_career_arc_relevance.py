from __future__ import annotations

from app.services.career_arc_relevance import (
    choose_stories,
    rank_stories,
    strengths_proved_by,
    words,
)
from tests.career_arc_builders import document, role, story, strength


def _titles(ranked) -> list[str]:
    return [item.title for _, item in ranked]


def test_words_drop_short_and_filler_words_and_keep_tech_names():
    kept = words("The C++ and Node.js stack, built with Postgres")

    assert {"node.js", "stack", "postgres"} <= kept
    assert "the" not in words("The and of")


def test_the_story_sharing_most_words_with_the_company_comes_first():
    arc = document(
        role("A", story("Gardening app")),
        role("B", story("Kafka event pipeline", skills=["Kafka", "Postgres"])),
    )

    ranked = rank_stories(arc, "We run Kafka and Postgres for payments", limit=2)

    assert _titles(ranked)[0] == "Kafka event pipeline"


def test_the_role_stack_counts_as_part_of_a_story():
    arc = document(
        role("A", story("Unrelated title"), stack=["Rust"]),
        role("B", story("Another unrelated")),
    )

    assert _titles(rank_stories(arc, "Rust shop", limit=1)) == ["Unrelated title"]


def test_featured_wins_a_tie():
    arc = document(
        role("A", story("One", skills=["Kafka"]), story("Two", skills=["Kafka"], featured=True))
    )

    assert _titles(rank_stories(arc, "Kafka shop", limit=1)) == ["Two"]


def test_document_order_breaks_the_rest_of_a_tie():
    arc = document(
        role("A", *[story(name, skills=["Kafka"]) for name in ("First", "Second", "Third")])
    )

    assert _titles(rank_stories(arc, "Kafka shop", limit=3)) == ["First", "Second", "Third"]


def test_a_story_sharing_no_words_with_the_company_is_not_returned():
    arc = document(role("A", story("Kafka pipeline", skills=["Kafka"]), story("Gardening app")))

    assert _titles(rank_stories(arc, "We deliver flowers by subscription", limit=3)) == []


def test_featured_alone_does_not_pull_in_an_unrelated_story():
    arc = document(role("A", story("Gardening app", featured=True)))

    assert rank_stories(arc, "Kafka payments", limit=3) == []


def test_stories_hidden_from_outreach_are_never_chosen():
    arc = document(role("A", story("Hidden Kafka", skills=["Kafka"], use_in_outreach=False)))

    assert rank_stories(arc, "Kafka", limit=3) == []


def test_the_limit_is_respected_and_the_role_comes_with_each_story():
    arc = document(role("Payly", *[story(f"S{i}", skills=["Kafka"]) for i in range(10)]))

    ranked = rank_stories(arc, "Kafka services", limit=3)

    assert len(ranked) == 3
    assert all(owner.organization == "Payly" for owner, _ in ranked)


def test_an_arc_with_no_stories_gives_nothing():
    assert rank_stories(document(role("A")), "anything", limit=3) == []


def _picked(arc, context, limit=3):
    return [item.title for _, item in choose_stories(arc, context, limit=limit)]


def test_technical_stories_lead_and_a_non_technical_one_stays_out_when_nothing_points_at_it():
    arc = document(
        role(
            "Payly",
            *[
                story(name, skills=["payments"])
                for name in ("Queue rebuild", "Billing move", "Search speed-up")
            ],
        ),
        role("Society", story("Coding clinic"), kind="organization"),
    )

    assert _picked(arc, "payments platform") == ["Queue rebuild", "Billing move", "Search speed-up"]


def test_an_unrelated_company_gets_no_stories_at_all():
    arc = document(role("Payly", story("Queue rebuild", skills=["Kafka"])))

    assert _picked(arc, "We deliver flowers by subscription") == []


def test_a_non_technical_story_takes_one_slot_when_the_company_text_points_at_it():
    arc = document(
        role(
            "Payly",
            *[
                story(name, skills=["Kafka"])
                for name in ("Queue rebuild", "Billing move", "Search speed-up")
            ],
        ),
        role("Society", story("Coding clinic"), story("Book club"), kind="organization"),
    )

    picked = _picked(arc, "Kafka team that values mentoring and a strong culture")

    assert picked == ["Queue rebuild", "Billing move", "Coding clinic"]


def test_only_one_non_technical_story_is_ever_chosen():
    arc = document(
        role("Payly", story("Queue rebuild", skills=["Kafka"])),
        role("Society", story("Clinic"), story("Talks"), story("Events"), kind="volunteering"),
    )

    picked = choose_stories(arc, "Kafka community mentoring leadership", limit=3)

    assert sum(1 for owner, _ in picked if owner.kind == "volunteering") == 1


def test_shared_words_alone_can_earn_a_non_technical_slot():
    arc = document(
        role("Payly", story("Queue rebuild")),
        role(
            "Code Club",
            story("Teaching Python to kids", skills=["Python"]),
            kind="organization",
            cause="Teach Python",
        ),
    )

    assert "Teaching Python to kids" in _picked(arc, "Python tutoring for kids")


def test_a_giving_story_hidden_from_outreach_is_never_chosen_even_when_it_points_at_the_company():
    arc = document(
        role("Payly", story("Queue rebuild")),
        role(
            "Fund",
            story("Paid fees", use_in_outreach=False),
            kind="giving",
            cause="community education",
        ),
    )

    assert _picked(arc, "Queue systems community education mission") == ["Queue rebuild"]


def test_with_no_technical_stories_the_non_technical_one_can_still_be_chosen():
    arc = document(role("Society", story("Coding clinic"), kind="organization"))

    assert _picked(arc, "mentoring community") == ["Coding clinic"]


def test_strengths_are_returned_when_a_chosen_story_proves_them():
    proof, other = story("Onboarding interns"), story("Billing move")
    arc = document(
        role("Intimec", proof, other),
        strengths=[
            strength("Mentoring", proof, source="accepted"),
            strength("Ownership", other, source="written"),
        ],
    )

    assert [s.skill for s in strengths_proved_by(arc, [proof])] == ["Mentoring"]


def test_a_suggested_strength_is_not_used_until_the_user_accepts_it():
    proof = story("Onboarding interns")
    arc = document(
        role("Intimec", proof), strengths=[strength("Mentoring", proof, source="suggested")]
    )

    assert strengths_proved_by(arc, [proof]) == []
