from pydantic import BaseModel, ConfigDict

from app.journeys.spec import JourneySpec


class FakeIntent(BaseModel):
    model_config = ConfigDict(extra="forbid")

    target_roles: list[str] = []
    note: str = ""


def fake_journey(key: str = "fake", kinds: tuple[str, ...] = ("fake_run",)) -> JourneySpec:
    return JourneySpec(
        key=key,
        label=key,
        intent_model=FakeIntent,
        profile_fields=("target_roles",),
        run_kinds=kinds,
        pipelines={kind: f"{kind}_job" for kind in kinds},
    )
