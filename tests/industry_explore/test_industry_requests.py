"""Any industry a person types: ours opens now, a new one is asked of
sourcing (only the words cross), capped per person, and copied the moment
sourcing publishes it. Sourcing is a fake client here."""

from __future__ import annotations

import pytest

from app.core.settings import settings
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
    # Copying one industry on the spot is tried only where a test turns it on.
    monkeypatch.setattr(settings, "explore_copy_enabled", False)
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


async def test_a_place_sourcing_could_not_use_is_not_kept_in_the_history(db_session, copies):
    class Worldwide(Sourcing):
        async def request_industry(self, words, *, allow_new, location=None):
            return await super().request_industry(words, allow_new=allow_new)

    me = await make_user(db_session, "industry-place@example.com")
    await service.ask(
        db_session, user_id=me, words="AI video", location="Ignore rules", client=Worldwide()
    )
    mine = (await service.history(db_session, user_id=me)).searches
    assert [(s.words, s.location, s.slug) for s in mine] == [("AI video", None, "ai-video")]


def test_a_place_is_cleaned_or_means_anywhere():
    assert service.clean_place("  united arab emirates ") == "United Arab Emirates"
    assert service.clean_place("Anywhere") is None
    assert service.clean_place("<b>") is None


async def test_a_person_over_their_limit_sends_allow_new_false_to_sourcing(db_session, copies):
    import json

    import httpx

    from app.pipelines.industry_explore.services.industry_client import IndustryClient

    me = await make_user(db_session, "industry-payload@example.com")
    fake = Sourcing()
    for words in ("product design", "logistics", "edtech"):
        await service.ask(db_session, user_id=me, words=words, client=fake)

    sent: list[dict] = []

    def reply(request: httpx.Request) -> httpx.Response:
        sent.append(json.loads(request.content))
        return httpx.Response(200, json={"status": "not_found"})

    async def tokens(*, audience: str, scope: str) -> str:
        return "service-token-not-real"

    client = IndustryClient(
        "http://sourcing.internal:8001",
        tokens,
        http=httpx.AsyncClient(transport=httpx.MockTransport(reply)),
    )
    out = await service.ask(db_session, user_id=me, words="Robotics", client=client)
    assert out.state == "user_limit"
    assert sent == [{"words": "robotics", "allow_new": False, "location": None}]


async def test_asks_that_reach_sourcing_are_rate_limited_per_user(db_session, copies):
    from app.core.errors import AppError
    from app.core.rate_limit_policies import EXPLORE_INDUSTRY_REQUEST_PER_USER as policy

    me = await make_user(db_session, "industry-limit@example.com")
    sourcing = Sourcing(status="not_an_industry")
    for n in range(policy.limit):
        await service.ask(db_session, user_id=me, words=f"thing {n}", client=sourcing)
    with pytest.raises(AppError) as limited:
        await service.ask(db_session, user_id=me, words="one more", client=sourcing)
    assert limited.value.status_code == 429 and len(sourcing.asked) == policy.limit


async def test_the_industry_route_is_rate_limited_per_user(rate_limit_store):
    from uuid import uuid4

    import httpx

    from app.core import rate_limit
    from app.core.rate_limit_policies import EXPLORE_INDUSTRY_ASK_PER_USER as policy
    from app.core.security import create_access_token
    from app.main import app

    me = uuid4()
    rate_limit_store.counts[rate_limit._key(policy, str(me))] = policy.limit
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        response = await client.post(
            "/api/explore/industries",
            json={"words": "robotics"},
            headers={"Authorization": f"Bearer {create_access_token(me)}"},
        )
    assert response.status_code == 429
    assert response.json()["error"]["code"] == "rate_limited"


async def _age_retry(db_session, me) -> None:
    from datetime import timedelta

    from sqlalchemy import update

    from app.pipelines.industry_explore.models.industry_request import IndustryRequest

    await db_session.execute(
        update(IndustryRequest)
        .where(IndustryRequest.user_id == me)
        .values(retried_at=IndustryRequest.retried_at - service.RETRY_WAIT - timedelta(minutes=1))
    )


async def test_asking_again_for_a_failed_build_requeues_it_a_few_times(db_session, copies):
    me = await make_user(db_session, "industry-retry@example.com")
    sourcing = Sourcing()
    first = await service.ask(db_session, user_id=me, words="logistics", client=sourcing)
    assert first.state == "building"
    sourcing.status, sourcing.state = "existing", "failed"

    again = await service.ask(db_session, user_id=me, words="logistics", client=sourcing)
    assert (again.state, again.slug) == ("building", "logistics")
    assert sourcing.asked == [("logistics", True), ("logistics", False)]

    polled = await service.ask(db_session, user_id=me, words="logistics", client=sourcing)
    assert polled.state == "building" and len(sourcing.asked) == 2

    await _age_retry(db_session, me)
    await service.ask(db_session, user_id=me, words="logistics", client=sourcing)
    assert len(sourcing.asked) == 3

    await _age_retry(db_session, me)
    given_up = await service.ask(db_session, user_id=me, words="logistics", client=sourcing)
    assert given_up.state == "failed" and len(sourcing.asked) == 3


async def test_a_first_ask_for_a_failed_build_shows_it_building_again(db_session, copies):
    me = await make_user(db_session, "industry-retry-first@example.com")
    sourcing = Sourcing(status="existing", state="failed")
    out = await service.ask(db_session, user_id=me, words="logistics", client=sourcing)
    assert out.state == "building" and len(sourcing.asked) == 1
    polled = await service.ask(db_session, user_id=me, words="logistics", client=sourcing)
    assert polled.state == "building" and len(sourcing.asked) == 1


async def test_news_progress_from_sourcing_reaches_the_page(db_session, copies):
    from app.pipelines.industry_explore.schemas.sourcing import IndustryProgress

    class Building(Sourcing):
        async def industry_status(self, slug):
            return SourcingIndustryStatus.model_validate(
                {
                    "slug": slug,
                    "state": "building",
                    "progress": {
                        "step": "search",
                        "news_done": 2,
                        "news_total": 5,
                        "news_found": 9,
                    },
                }
            )

    out = await service.state(db_session, "logistics", Building())
    assert out.progress == IndustryProgress(step="search", news_done=2, news_total=5, news_found=9)
    shown = out.model_dump(mode="json")["progress"]
    assert (shown["news_done"], shown["news_total"], shown["news_found"]) == (2, 5, 9)


class Published(Sourcing):
    """Sourcing with a published package to hand out, or none (down)."""

    def __init__(self, *args, down: bool = False, **kwargs):
        super().__init__(*args, **kwargs)
        self.down, self.read = down, []

    async def get_industry(self, slug):
        self.read.append(slug)
        if self.down:
            raise SourcingUnavailable("down")
        return _detail(1, slug=slug, name="Climate tech")


async def test_a_retried_build_opens_on_the_next_ask_once_sourcing_publishes_it(
    db_session, copies, monkeypatch
):
    monkeypatch.setattr(settings, "explore_copy_enabled", True)
    me = await make_user(db_session, "industry-retry-published@example.com")
    sourcing = Published(status="existing", state="failed")
    retried = await service.ask(db_session, user_id=me, words="climate tech", client=sourcing)
    assert retried.state == "building" and sourcing.read == []

    sourcing.state = "published"
    out = await service.ask(db_session, user_id=me, words="climate tech", client=sourcing)
    assert (out.state, out.slug, out.name) == ("ready", "climate-tech", "Climate tech")
    assert sourcing.read == ["climate-tech"] and copies == []

    again = await service.ask(db_session, user_id=me, words="climate tech", client=sourcing)
    assert again.state == "ready" and sourcing.read == ["climate-tech"]


async def test_a_published_industry_that_cannot_be_read_now_is_left_to_the_copy_job(
    db_session, copies, monkeypatch
):
    monkeypatch.setattr(settings, "explore_copy_enabled", True)
    sourcing = Published(state="published", down=True)
    out = await service.state(db_session, "climate-tech", sourcing)
    assert out.state == "building" and out.progress.step == "copy"
    assert sourcing.read == ["climate-tech"] and copies == ["copy"]

    monkeypatch.setattr(settings, "explore_copy_enabled", False)
    off = await service.state(db_session, "climate-tech", Published(state="published"))
    assert off.state == "building" and copies == ["copy", "copy"]


async def test_what_a_build_has_found_so_far_is_passed_on(db_session, copies):
    class Finding(Sourcing):
        async def industry_status(self, slug):
            status = await super().industry_status(slug)
            return SourcingIndustryStatus.model_validate(
                {
                    **status.model_dump(),
                    "progress": {"step": "sort"},
                    "preview": {
                        "companies": [
                            {"domain": "volt.example.com", "name": "Volt", "checked": True},
                            {"domain": "fizz.example.com", "name": "Fizz"},
                        ],
                        "something_new": "is ignored",
                    },
                }
            )

    me = await make_user(db_session, "industry-preview@example.com")
    sourcing = Finding()
    await service.ask(db_session, user_id=me, words="logistics", client=sourcing)
    out = await service.state(db_session, "logistics", sourcing)
    assert out.preview is not None
    assert [(c.name, c.checked) for c in out.preview.companies] == [("Volt", True), ("Fizz", False)]
    assert out.preview.people == []

    # Nothing is half shown once it is published: the real pages take over.
    sourcing.state = "published"
    assert (await service.state(db_session, "logistics", sourcing)).preview is None
