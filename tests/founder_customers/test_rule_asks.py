"""The founder's checks sent as rules, and the answers back in the rating."""

from __future__ import annotations

import pytest

from app.journeys.founder import routes_fit
from app.pipelines.founder_customers.schemas.fit import FounderCheck, FounderChecksIn
from app.pipelines.founder_customers.services import fit, rule_asks
from tests.founder_customers.test_fit import TYPES, answers, customer, rated
from tests.founder_customers.test_outreach import (
    CUSTOMER,
    _finished_run,
    _founder,
    queue,  # noqa: F401 - fixture
)

BASIS = {"types": TYPES, "works_with": ["Zendesk"]}
CHAT = FounderCheck(id="chat", label="Has a support chat", kind="mentions", words=["live chat"])
AGENCY = FounderCheck(id="agency", label="Not an agency", kind="avoid", words=["agency"])
QUOTE = "Our team answers you in the chat window day and night."


def told(check: FounderCheck, answer: str, quote: str = QUOTE, **over):
    rule = rule_asks.rule_for(check, **BASIS)
    given = {"id": rule.id, "answer": answer, "quote": quote, "url": "https://acme.example", **over}
    return customer(why="", proof=[], rules=[given])


def result_of(check: FounderCheck, one):
    [result] = rated(one, [check]).checks
    return result


def test_only_what_a_page_can_answer_is_asked():
    rules = rule_asks.rules_for([*fit.default_checks(["Zendesk"]), CHAT], **BASIS)
    assert len(rules) == 4
    assert [r.within_days for r in rules] == [None, 180, None, None]
    assert rules[0].words == ["Hiring DevOps engineers"] and rules[2].words == ["Zendesk"]
    assert "live chat" in rules[3].text and "Has a support chat" in rules[3].text


def test_a_rule_never_carries_an_email_address():
    check = FounderCheck(
        id="a", label="Writes from a@b.example", kind="mentions", words=["a@b.example", "chat"]
    )
    rule = rule_asks.rule_for(check, **BASIS)
    assert rule.words == ["chat"] and "@" not in rule.text
    only = check.model_copy(update={"words": ["a@b.example"]})
    assert rule_asks.rule_for(only, **BASIS) is None


@pytest.mark.parametrize(
    ("check", "answer", "expected"),
    [(CHAT, "yes", "pass"), (CHAT, "no", "fail"), (AGENCY, "yes", "fail"), (AGENCY, "no", "pass")],
)
def test_an_answer_decides_what_the_words_could_not(check, answer, expected):
    result = result_of(check, told(check, answer))
    assert (result.result, result.url) == (expected, "https://acme.example")
    assert QUOTE in result.reason


def test_the_exact_words_win_over_an_answer():
    one = told(CHAT, "no").model_copy(update={"why": "They offer live chat"})
    assert result_of(CHAT, one).result == "pass"


def test_a_changed_check_never_takes_an_old_answer():
    changed = CHAT.model_copy(update={"words": ["phone line"]})
    assert result_of(changed, told(CHAT, "yes")).result == "unknown"


def test_an_answered_signal_and_date_count_like_ones_found_by_their_words():
    signals, recent = fit.default_checks([])[:2]
    plain = rated(customer(why="", proof=[]), [signals, recent])
    one = told(signals, "yes")
    dated = rule_asks.rule_for(recent, **BASIS)
    one = one.model_copy(
        update={
            "rules": [
                *one.rules,
                one.rules[0].model_copy(update={"id": dated.id, "date": "2026-11-12"}),
            ]
        }
    )
    read = rated(one, [signals, recent])
    assert answers(read) == {"signals": "pass", "recent": "pass"}
    assert read.fit.score == plain.fit.score + 50
    assert fit.main_reason(read.checks) == QUOTE


async def test_trying_checks_shows_what_moves_and_saves_nothing(db_session, queue):  # noqa: F811
    user_id, goal, product = await _founder(db_session, "try@founder.test")
    where = {"goal_id": goal.id, "product_id": product.id, "user_id": user_id, "db": db_session}
    tried = FounderChecksIn(
        checks=[FounderCheck(id="no", label="Never this", kind="avoid", words=["the"])]
    )
    assert (await routes_fit.preview_checks(body=tried, **where)).companies == []

    said = {**CUSTOMER, "why": "They run the labs", "name": "Labs Co", "url": "https://l.example"}
    unread = {**CUSTOMER, "name": "Unread", "url": "https://u.example", "checked": False}
    await _finished_run(db_session, user_id, goal, product.id, [said, unread])
    preview = await routes_fit.preview_checks(body=tried, **where)
    [company] = preview.companies
    [tally] = preview.checks
    assert (tally.passes, tally.fails, tally.unknown) == (0, 1, 0)

    assert (company.name, company.fails) == ("Labs Co", ["Never this"])
    assert (await routes_fit.get_checks(**where)).saved is False
