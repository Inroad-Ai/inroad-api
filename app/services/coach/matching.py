from __future__ import annotations

from app.pipelines.state import ProfileSnapshot
from app.services import career_fields, match_suggestions
from app.services.coach.core import Manifest, Want


def _shows_work(profile: ProfileSnapshot) -> bool:
    """Projects are proof where work can be shown (code, designs, research);
    a nurse or a chef is not asked for one."""
    field, _ = career_fields.field_of(profile)
    return field is None or field.proof is not career_fields.Proof.none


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
            lambda p: not p.projects and _shows_work(p),
        ),
    ),
    signals=match_suggestions.signals,
)
