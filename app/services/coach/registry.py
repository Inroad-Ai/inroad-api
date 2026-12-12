from __future__ import annotations

from app.pipelines.state import ProfileSnapshot
from app.services.coach import matching
from app.services.coach.core import Candidate, Manifest, advise

MANIFESTS: dict[str, Manifest] = {matching.MANIFEST.pipeline: matching.MANIFEST}


def nudges_for(
    pipeline: str, profile: ProfileSnapshot, observed: dict[str, int]
) -> list[Candidate]:
    return advise(MANIFESTS[pipeline], profile, observed)
