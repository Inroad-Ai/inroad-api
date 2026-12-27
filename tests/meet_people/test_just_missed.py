"""Who nearly made the list, and letting one of them in."""

from __future__ import annotations

from collections import Counter
from uuid import uuid4

import pytest

from app.journeys.meet_people.schemas import MeetPeopleIntent
from app.models.do_not_contact import DoNotContact
from app.pipelines.meet_people.schemas.meet import Candidate, NearMiss
from app.pipelines.meet_people.services import gates, just_missed
from app.pipelines.meet_people.services.common_ground import ProfileFacts
from tests.helpers import make_user
from tests.meet_people.fakes import meet_goal
from tests.meet_people.test_conversations import _setup, api  # noqa: F401 - fixture

pytestmark = pytest.mark.asyncio

INTENT = MeetPeopleIntent(who="Founders", why="Learn about sensors")


def someone(name: str, org: str, **values) -> Candidate:
    return Candidate(
        name=name,
        title="Founder",
        org=org,
        org_domain=f"{org.lower()}.example.com",
        sources=[{"url": "https://x.example.com/team", "kind": "team_page", "quote": name}],
        **values,
    )


async def test_the_gate_hands_back_those_over_the_limit():
    async def never(email, domain):
        return False

    people = [someone(f"Person {n}", "Acme") for n in range(5)]
    over: list[Candidate] = []

    await gates.gate(people, known=[], is_blocked=never, removed=Counter(), over_limit=over)

    assert [p.name for p in over] == ["Person 3", "Person 4"]


async def test_five_are_kept_close_matches_first_and_never_someone_kept():
    kept = someone("Kept Person", "Acme")
    missed = [
        NearMiss(reason=just_missed.FULL, person=someone(f"Full {n}", "Big")) for n in "abcdef"
    ]
    missed += [
        NearMiss(reason=just_missed.CLOSE, person=someone("Close One", "Small", fit=55)),
        NearMiss(reason=just_missed.CLOSE, person=kept),
    ]

    chosen = just_missed.pick(missed, kept=[kept], intent=INTENT, plan=None, me=ProfileFacts())

    assert len(chosen) == 5 and chosen[0].person.name == "Close One"
    assert all(c.person.fit is not None for c in chosen)


async def _searched(db_session, api, login: str):  # noqa: F811
    from app.pipelines.meet_people.db import meet_people as meet_db

    user_id, goal, _, _, base = await _setup(db_session, api, login)
    missed = [
        NearMiss(reason=just_missed.CLOSE, person=someone("Sana Noor", "Loom", fit=55)),
        NearMiss(reason=just_missed.FULL, person=someone("Omar Ali", "Dial", fit=50)),
    ]
    # Its own newer result: the test runs in one transaction, so times would tie.
    result = await meet_db.latest_result(db_session, user_id=user_id, goal_id=goal.id)
    run_id = result.run_id
    await db_session.delete(result)
    await db_session.flush()
    await meet_db.save_run(
        db_session,
        user_id=user_id,
        goal_id=goal.id,
        run_id=run_id,
        people=[],
        plan=None,
        counts={},
        notes=[],
        just_missed=just_missed.stored(
            just_missed.pick(missed, kept=[], intent=INTENT, plan=None, me=ProfileFacts())
        ),
    )
    return user_id, goal, base


async def test_someone_let_in_joins_the_list_once(db_session, api):  # noqa: F811
    _, _, base = await _searched(db_session, api, "missed@example.com")
    before = (await api.get(f"{base}/just-missed")).json()
    sana = next(m for m in before if m["name"] == "Sana Noor")

    first = await api.post(f"{base}/just-missed/{sana['id']}/let-in")
    second = await api.post(f"{base}/just-missed/{sana['id']}/let-in")
    after = (await api.get(f"{base}/just-missed")).json()
    unknown = await api.post(f"{base}/just-missed/{uuid4()}/let-in")

    assert sana["reason"] == just_missed.CLOSE
    assert sana["source_url"] == "https://x.example.com/team"
    assert first.status_code == 200 and first.json()["id"] == second.json()["id"]
    assert first.json()["sources"][0]["quote"] == "Sana Noor"
    assert [m["name"] for m in after] == ["Omar Ali"]
    assert unknown.json()["error"]["code"] == "just_missed_not_found"


async def test_a_blocked_or_another_users_near_miss_is_not_offered(db_session, api):  # noqa: F811
    user_id, goal, base = await _searched(db_session, api, "missed-blocked@example.com")
    before = (await api.get(f"{base}/just-missed")).json()
    omar = next(m for m in before if m["name"] == "Omar Ali")
    db_session.add(DoNotContact(user_id=user_id, kind="domain", value="dial.example.com"))
    await db_session.flush()

    listed = (await api.get(f"{base}/just-missed")).json()
    blocked = await api.post(f"{base}/just-missed/{omar['id']}/let-in")
    stranger = await make_user(db_session, "missed-stranger@example.com")
    theirs = await meet_goal(db_session, stranger)
    api.sign_in(stranger)
    across = await api.post(
        f"/api/goals/{theirs.id}/meet-people/just-missed/{before[0]['id']}/let-in"
    )

    assert [m["name"] for m in listed] == ["Sana Noor"]
    assert blocked.status_code == 404
    assert across.status_code == 404
    assert (await api.get(f"{base}/just-missed")).json()["error"]["code"] == "goal_not_found"
    assert goal.user_id == user_id
