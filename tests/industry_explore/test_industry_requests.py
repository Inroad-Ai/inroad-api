"""Any industry a person types: ours opens now, a new one is asked of
sourcing (only the words cross), capped per person, and copied the moment
sourcing publishes it. Sourcing is a fake client here."""

from __future__ import annotations

import pytest

from app.pipelines.industry_explore.db import industries as industries_db
from app.pipelines.industry_explore.schemas.sourcing import (
    SourcingIndustryRequest,
    SourcingIndustryStatus,
)
from app.pipelines.industry_explore.services import industry_requests as service
from app.services.sourcing_client import SourcingUnavailable
from tests.helpers import make_user
from tests.industry_explore.test_explore import _detail


class Sourcing:
    def __init__(self, status: str = "created", state: str = "building", fail: bool = False):
        self.status, self.state, self.fail = status, state, fail
        self.asked: list[tuple[str, bool]] = []

    async def request_industry(self, words, *, allow_new, location=None):
        if self.fail:
            raise SourcingUnavailable("down")
        self.asked.append((words, allow_new) if location is None else (words, allow_new, location))
        if self.status == "created" and not allow_new:
            return SourcingIndustryRequest(status="not_found")
        slug = "-".join([*words.split(), *(location or "").lower().split()])
        name = f"{words.title()} in {location}" if location else words.title()
        return SourcingIndustryRequest(status=self.status, slug=slug, name=name)

    async def industry_status(self, slug):
        return SourcingIndustryStatus(slug=slug, name=slug, state=self.state, companies=7)


@pytest.fixture
def copies(monkeypatch):
    queued: list[str] = []

    async def soon():
        queued.append("copy")

    monkeypatch.setattr(service, "_copy_soon", soon)
    return queued


async def test_a_new_industry_is_asked_once_and_built(db_session, copies):
    me = await make_user(db_session, "industry-ask@example.com")
    sourcing = Sourcing()
    out = await service.ask(db_session, user_id=me, words=" Product  Design ", client=sourcing)
    assert (out.state, out.slug) == ("building", "product-design")
    assert sourcing.asked == [("product design", True)]

    again = await service.ask(db_session, user_id=me, words="product design", client=sourcing)
    assert again.state == "building" and len(sourcing.asked) == 1

    sourcing.state = "published"
    published = await service.state(db_session, "product-design", sourcing)
    assert published.state == "building" and copies == ["copy"]


async def test_an_industry_we_have_opens_now(db_session, copies):
    await industries_db.replace(db_session, _detail(1))
    me = await make_user(db_session, "industry-have@example.com")
    sourcing = Sourcing(status="existing")
    out = await service.ask(db_session, user_id=me, words="Climate tech", client=sourcing)
    assert (out.state, out.slug, out.name) == ("ready", "climate-tech", "Climate tech")
    assert copies == []


async def test_each_person_may_start_three_new_industries(db_session, copies):
    me = await make_user(db_session, "industry-cap@example.com")
    other = await make_user(db_session, "industry-other@example.com")
    sourcing = Sourcing()
    for words in ("product design", "logistics", "edtech"):
        assert (await service.ask(db_session, user_id=me, words=words, client=sourcing)).state == (
            "building"
        )
    capped = await service.ask(db_session, user_id=me, words="robotics", client=sourcing)
    assert capped.state == "user_limit" and sourcing.asked[-1] == ("robotics", False)
    theirs = await service.ask(db_session, user_id=other, words="robotics", client=sourcing)
    assert theirs.state == "building" and sourcing.asked[-1] == ("robotics", True)


@pytest.mark.parametrize(
    ("status", "state"),
    [("not_an_industry", "not_an_industry"), ("daily_limit", "daily_limit")],
)
async def test_nothing_is_recorded_without_an_industry(db_session, copies, status, state):
    me = await make_user(db_session, f"industry-{status}@example.com")
    out = await service.ask(db_session, user_id=me, words="hello", client=Sourcing(status=status))
    assert out.state == state and out.slug is None
    assert await service.requests_db.count_created(db_session, user_id=me) == 0


async def test_sourcing_down_or_bad_words_never_break_the_page(db_session, copies):
    me = await make_user(db_session, "industry-down@example.com")
    down = await service.ask(db_session, user_id=me, words="logistics", client=Sourcing(fail=True))
    assert down.state == "unavailable"
    for words in ("x", "123", "y" * 81):
        assert (
            await service.ask(db_session, user_id=me, words=words, client=Sourcing())
        ).state == ("not_an_industry")


async def test_searches_are_kept_per_person_with_their_area(db_session, copies):
    me = await make_user(db_session, "industry-history@example.com")
    other = await make_user(db_session, "industry-history-2@example.com")
    sourcing = Sourcing()
    await service.ask(db_session, user_id=me, words="AI video", client=sourcing)
    here = await service.ask(
        db_session, user_id=me, words="AI video", location=" pakistan ", client=sourcing
    )
    assert here.slug == "ai-video-pakistan"
    assert sourcing.asked[-1] == ("ai video", True, "Pakistan")
    anywhere = await service.ask(
        db_session, user_id=me, words="ai video", location="Anywhere", client=sourcing
    )
    assert anywhere.slug == "ai-video" and len(sourcing.asked) == 2

    mine = (await service.history(db_session, user_id=me)).searches
    assert [(s.words, s.location, s.slug) for s in mine] == [
        ("AI video", None, "ai-video"),
        ("AI video", "Pakistan", "ai-video-pakistan"),
    ]
    assert (await service.history(db_session, user_id=other)).searches == []

    assert not await service.hide_search(db_session, user_id=other, search_id=mine[0].id)
    assert await service.hide_search(db_session, user_id=me, search_id=mine[0].id)
    left = (await service.history(db_session, user_id=me)).searches
    assert [s.slug for s in left] == ["ai-video-pakistan"]


def test_a_place_is_cleaned_or_means_anywhere():
    assert service.clean_place("  united arab emirates ") == "United Arab Emirates"
    assert service.clean_place("Anywhere") is None
    assert service.clean_place("<b>") is None
