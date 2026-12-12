from __future__ import annotations

from app.pipelines.state import ProfileSnapshot


class JobSeekerIntent(ProfileSnapshot):
    """What a job-seeker goal searches for: the profile facts the match reads,
    copied when the goal is created."""
