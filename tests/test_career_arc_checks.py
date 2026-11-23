from __future__ import annotations

from app.services.career_arc_checks import find_unsupported_numbers
from tests.career_arc_builders import story


def test_numbers_found_in_the_source_pass():
    item = story(outcome="Lost orders fell from 4% to 0.2%.")

    assert find_unsupported_numbers([item], "Orders went from 4% to under 0.2%") == []


def test_a_number_missing_from_the_source_is_flagged():
    item = story(outcome="Lost orders fell to 0.1% and revenue rose 11%.")

    warnings = find_unsupported_numbers([item], "Lost orders fell from 4% to 0.2%")

    assert [(w.field, w.value, w.reason) for w in warnings] == [
        ("outcome", "0.1%", "number_not_in_source"),
        ("outcome", "11%", "number_not_in_source"),
    ]
    assert all(w.item_id == item.id for w in warnings)


def test_thousands_separators_are_ignored():
    assert (
        find_unsupported_numbers([story(outcome="Served 2,000 users")], "We served 2000 users")
        == []
    )


def test_a_percent_is_supported_by_the_bare_number():
    assert find_unsupported_numbers([story(outcome="Cut errors by 4%")], "dropped 4 percent") == []


def test_a_repeated_unsupported_number_is_flagged_once_per_field():
    assert len(find_unsupported_numbers([story(outcome="Up 9% and then 9% again")], "none")) == 1


def test_skills_and_links_are_not_checked():
    item = story(skills=["Python 3"], links=["https://example.com/v2/1234"])

    assert find_unsupported_numbers([item], "no digits here") == []


def test_every_checked_text_field_is_covered():
    item = story(situation="3 outages", trade_offs="5 options", limits="2 caveats")

    flagged = {w.field for w in find_unsupported_numbers([item], "")}

    assert flagged == {"situation", "trade_offs", "limits"}


def test_stories_in_many_roles_are_all_checked():
    first, second = story("A", outcome="Saved 7%"), story("B", outcome="Saved 8%")

    warnings = find_unsupported_numbers([first, second], "")

    assert {w.item_id for w in warnings} == {first.id, second.id}
