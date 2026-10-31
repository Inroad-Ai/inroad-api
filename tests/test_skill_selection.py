"""Which skills each discovery search carries: the role family's first, then
what the person used most recently. The baseline sent "C++ JavaScript" for
every search of a full-stack profile with 51 skills."""

from __future__ import annotations

from app.pipelines.state import ProfileSnapshot
from app.services.skill_selection import skills_for_roles

FULL_STACK = ProfileSnapshot(
    skills=["C++", "JavaScript", "React", "Next.js", "Node.js", "GraphQL", "AWS", "Excel"],
    work_history=[
        {"title": "Full Stack Engineer", "description": "React and Next.js apps on AWS"},
        {"title": "Backend Developer", "description": "Node.js and GraphQL APIs"},
    ],
    summary="I build React front ends and Node.js services.",
)


def test_each_role_gets_skills_from_its_family_ordered_by_recent_use():
    picked = skills_for_roles(
        FULL_STACK, ["Frontend Engineer", "Backend Engineer", "Software Engineer"]
    )
    assert picked[0] == ["React", "Next.js"]
    assert picked[1] == ["Node.js", "GraphQL"]
    # A generic role leans on what was used most, within software skills.
    assert "C++" not in picked[2] and "Excel" not in picked[2]


def test_without_a_family_match_use_alone_decides():
    profile = ProfileSnapshot(
        skills=["Excel", "Negotiation"],
        work_history=[{"title": "Manager", "description": "Negotiation with suppliers"}],
    )
    assert skills_for_roles(profile, ["Account Manager"]) == [["Negotiation", "Excel"]]
