"""History, the report numbers and the website checks. The database is real;
the founder's website is a fake transport."""

# ruff: noqa: F811 - the imported fixture is used by name
from __future__ import annotations

from datetime import UTC, datetime, timedelta

import httpx
import pytest

from app.journeys.founder import reporting
from app.models.outreach_draft import OutreachDraft
from app.models.person import Person
from app.pipelines.founder_customers.schemas.fit import CheckResult
from app.pipelines.founder_customers.services import fit, history, report, site_check
from tests.founder_customers.test_meetings import _setup
from tests.founder_customers.test_replies import api  # noqa: F401 - fixture
from tests.helpers import make_user

NOW = datetime(2027, 1, 13, 12, 0, tzinfo=UTC)  # a Wednesday
HTML = "<html><body><h1>Acme</h1><p>" + "word " * 60 + "</p>{links}</body></html>"
SECURE = {
    "content-type": "text/html",
    "strict-transport-security": "max-age=1",
    "x-content-type-options": "nosniff",
    "x-frame-options": "DENY",
    "referrer-policy": "no-referrer",
}


def _contact(person: str, **changes) -> history.ContactRow:
    values = {
        "person_id": person,
        "person": person,
        "company": f"{person} Ltd",
        "kind": "Shops",
        "added_at": NOW - timedelta(days=9),
    }
    return history.ContactRow(**(values | changes))


def _draft(sent_at: datetime | None) -> history.DraftRow:
    return history.DraftRow(
        id=str(sent_at),
        channel="email",
        first=True,
        created_at=NOW - timedelta(days=8),
        sent_at=sent_at,
    )


def test_the_report_counts_saved_rows_by_week():
    answered = _contact(
        "Ana",
        drafts=[_draft(NOW - timedelta(days=7))],
        replied_at=NOW - timedelta(days=3),
        call=history.CallRow(booked_at=NOW, starts_at=NOW, done=False, minutes=30),
        deal=history.DealRow(result="won", decided_at=NOW),
    )
    silent = _contact("Ben", drafts=[_draft(NOW)], kind="Banks")
    waiting = _contact("Cal", drafts=[_draft(None)])

    made = report.build(
        contacts=[answered, silent, waiting],
        found_at=[NOW, None],
        left_out=["too_big", "too_big", "chain"],
        now=NOW,
    )

    assert made.totals.model_dump() == {
        "found": 2,
        "written": 2,
        "sent": 2,
        "answered": 1,
        "calls": 1,
        "won": 1,
    }
    assert made.reply_rate == 0.5
    assert [w.start.isoformat() for w in made.weeks][-2:] == ["2027-01-04", "2027-01-11"]
    assert (made.weeks[-2].sent, made.weeks[-1].sent, made.weeks[-2].answered) == (1, 1, 1)
    assert [(k.label, k.answered, k.written) for k in made.by_kind] == [
        ("Shops", 1, 1),
        ("Banks", 0, 1),
    ]
    assert [(t.name, t.days) for t in made.answer_times] == [("Ana Ltd", 4)]
    assert [(left.reason, left.count) for left in made.left_out] == [("too_big", 2), ("chain", 1)]
    assert (made.drafts_waiting, made.next_to_send) == (1, "Cal Ltd")


def test_the_report_counts_answers_by_reason():
    sent = [_draft(NOW - timedelta(days=7))]
    made = report.build(
        contacts=[
            _contact("Ana", drafts=sent, reason="Hiring for support"),
            _contact("Ben", drafts=sent, reason="New AI agent", replied_at=NOW),
            _contact("Cal", drafts=sent),
            _contact("Dee", reason="Never written to"),
        ],
        found_at=[],
        left_out=[],
        now=NOW,
    )
    assert [(r.label, r.answered, r.written) for r in made.by_reason] == [
        ("New AI agent", 1, 1),
        ("Hiring for support", 0, 1),
    ]


def test_the_main_reason_is_the_signal_then_the_founders_own_check():
    def check(id: str, result: str, reason: str) -> CheckResult:
        return CheckResult(id=id, label=f"The {id} check", result=result, reason=reason)

    own = check("own", "pass", "Says refund: A refund took weeks")
    tool = check("tools", "pass", "Names Zendesk: We use Zendesk")
    signal = check("signals", "pass", "Shows: Hiring for support")
    assert fit.main_reason([tool, own, signal]) == "Hiring for support"
    assert fit.main_reason([tool, own]) == "The own check"
    assert fit.main_reason([tool]) == "The tools check"
    # A word that rules a company out, and a buyer called Names, are not reasons.
    failed = check("avoid", "fail", "Says agency: We are an agency")
    assert fit.main_reason([failed, check("person", "pass", "Names Okoro")]) is None
    assert reporting._reason({"checks": [{"old": "shape"}]}) is None


def test_an_empty_report_has_no_reply_rate():
    made = report.build(contacts=[], found_at=[], left_out=[], now=NOW)

    assert made.reply_rate is None and made.next_to_send is None
    assert len(made.weeks) == report.WEEKS


def test_history_says_who_did_what_newest_first():
    events = history.build(
        searches=[
            history.SearchRow(
                id="s1",
                product="Acme",
                status="completed",
                started_at=NOW - timedelta(days=10, seconds=40),
                finished_at=NOW - timedelta(days=10),
                companies=1,
            ),
            history.SearchRow(
                id="s2", product="Acme", status="running", started_at=NOW, finished_at=None
            ),
        ],
        reads=[],
        contacts=[_contact("Ana", drafts=[_draft(NOW - timedelta(days=1))], replied_at=NOW)],
        now=NOW,
    )

    assert [(e.kind, e.actor) for e in events] == [
        ("answered", "inroad"),
        ("email_sent", "you"),
        ("email_written", "inroad"),
        ("contact_added", "you"),
        ("search", "inroad"),
    ]
    assert events[-1].title == "Found 1 company"
    assert events[-1].steps[1].detail == "40 seconds"


def _site(request: httpx.Request) -> httpx.Response:
    url = str(request.url)
    if url.startswith("http://"):
        return httpx.Response(301, headers={"location": "https://acme.example.com/"})
    if request.url.path == "/robots.txt":
        return httpx.Response(200, text="User-agent: GPTBot\nDisallow: /private\n")
    if request.url.path == "/empty":
        return httpx.Response(200, headers=SECURE, text="<html><script>app()</script></html>")
    links = (
        '<a href="/pricing">p</a><a href="/private">x</a><a href="/empty">e</a>'
        '<a href="/file.pdf">f</a><a href="https://other.example.org/">o</a>'
    )
    return httpx.Response(200, headers=SECURE, text=HTML.format(links=links))


@pytest.mark.asyncio
async def test_the_site_check_measures_safety_and_readable_pages():
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(_site), follow_redirects=True
    ) as client:
        found = await site_check.check("https://acme.example.com/", client)

    assert found.status == "done" and found.seconds is not None
    assert [c.passed for c in found.safety] == [True] * 6
    assert {p.url.removeprefix("https://acme.example.com"): p.problem for p in found.pages} == {
        "/": None,
        "/pricing": None,
        "/private": "Your robots.txt file blocks AI assistants",
        "/empty": "The text only shows after scripts run",
    }


@pytest.mark.asyncio
async def test_a_site_that_does_not_open_says_so():
    def down(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("no", request=request)

    async with httpx.AsyncClient(transport=httpx.MockTransport(down)) as client:
        found = await site_check.check("https://acme.example.com/", client)

    assert found.status == "unreachable" and found.pages == []


@pytest.mark.asyncio
async def test_a_private_address_is_never_fetched():
    found = await site_check.check("http://127.0.0.1/")

    assert found.status == "unreachable"


@pytest.mark.asyncio
async def test_history_and_report_through_the_routes(db_session, api):
    user_id, goal, person_id, base, _ = await _setup(db_session, api, "report@founder.test")
    person = await db_session.get(Person, person_id)
    person.contacted_at = datetime.now(UTC) - timedelta(days=2)
    person.replied_at = datetime.now(UTC)
    db_session.add(
        OutreachDraft(
            user_id=user_id,
            goal_id=goal.id,
            person_id=person_id,
            channel="email",
            body="Hello",
            sent_at=person.contacted_at,
        )
    )
    await db_session.commit()

    made = (await api.get(f"{base}/report")).json()
    events = (await api.get(f"{base}/history")).json()["events"]

    assert (made["totals"]["written"], made["totals"]["answered"]) == (1, 1)
    assert made["reply_rate"] == 1
    assert [e["kind"] for e in events][0] == "answered"
    assert {"contact_added", "email_written", "email_sent"} <= {e["kind"] for e in events}

    api.sign_in(await make_user(db_session, "other-report@founder.test"))
    for path in ("report", "history"):
        assert (await api.get(f"{base}/{path}")).status_code == 404


@pytest.mark.asyncio
async def test_the_site_check_route_fetches_once(db_session, api, monkeypatch):
    _, goal, _, base, _ = await _setup(db_session, api, "site-check@founder.test")
    product = (await api.get(f"/api/goals/{goal.id}/founder/products")).json()["items"][0]
    asked: list[str] = []

    async def fake(website: str):
        asked.append(website)
        return site_check.SiteCheck(status="done", website=website, seconds=1.2)

    monkeypatch.setattr(site_check, "check", fake)
    reporting._checks.clear()
    at = f"{base}/products/{product['id']}/site-check"

    first = (await api.get(at)).json()
    second = (await api.get(at)).json()

    if product["intent"]["product"].get("website"):
        assert first["seconds"] == second["seconds"] == 1.2 and len(asked) == 1
    else:
        assert first["status"] == "no_site" and asked == []
    api.sign_in(await make_user(db_session, "other-site@founder.test"))
    assert (await api.get(at)).status_code == 404
