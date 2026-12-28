from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field

from pydantic import BaseModel

from app.outreach_writer.purpose import Purpose


@dataclass(frozen=True)
class JourneySpec:
    """Everything the goals core knows about a journey. A journey is added by
    writing its package and one line in registry.JOURNEYS, nothing else.

    `pipelines` maps each run kind to the arq job that runs it; every such job
    is called as job(ctx, run_id, user_id, goal_id). `jobs`, `router` and
    `snapshot_builder` are dotted "module:name" paths, imported only by the
    worker and the app, so a spec never imports the code it describes."""

    key: str
    label: str
    intent_model: type[BaseModel]
    # Profile facts copied into the goal's intent when it is created.
    profile_fields: tuple[str, ...]
    run_kinds: tuple[str, ...]
    pipelines: Mapping[str, str]
    jobs: tuple[str, ...] = ()
    router: str | None = None
    extra_routers: tuple[str, ...] = ()
    snapshot_builder: str | None = None
    # Title of the goal onboarding creates; the label when empty.
    default_title: str = ""
    # Names the goal from its intent, e.g. "Explore {industry}"; used when
    # every field it names is filled in.
    title_from_intent: str = ""
    schedules: tuple[str, ...] = field(default_factory=tuple)
    # What this journey's first outreach message is for. None: the generic one.
    outreach: Purpose | None = None
    # "module:name" of async (db, *, user_id, goal_id, limit) returning the person ids the
    # daily drafting may write to. Empty: the contacts chosen for the goal's companies.
    draft_candidates: str = ""
    # Every message waits for the person, even when they chose automatic sending: who to
    # write to was decided by a model for this one goal, not by a tested journey.
    always_ask: bool = False

    def job_names(self) -> frozenset[str]:
        return frozenset(path.partition(":")[2] for path in self.jobs)
