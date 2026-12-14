from __future__ import annotations

from app.services import match_suggestions
from app.services.coach.core import Manifest, Want

MANIFEST = Manifest(
    pipeline="matching",
    wants=(
        Want(
            "add_role",
            "Add the job titles you want, so we know what to search for.",
            lambda p: not p.target_roles,
        ),
        Want(
            "add_skills",
            "Add your skills, so openings are checked against what you can do.",
            lambda p: not p.skills,
        ),
        Want(
            "add_history",
            "Add your work history, so openings are matched to your level.",
            lambda p: not p.work_history,
        ),
        Want(
            "add_projects",
            "Add a project or two. They show what you can build and sharpen the match.",
            lambda p: not p.projects,
        ),
    ),
    signals=match_suggestions.signals,
)
