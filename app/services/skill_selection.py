"""Which of a person's skills each discovery search should carry: the ones
that belong to that role's family and that they have actually used, most
recent work first. Personal (work history, summary), so it runs here and
only the chosen generic skill names leave. A resume lists skills in no
useful order: the first two of 51 were "C++ JavaScript" for every search
(2026-10-31 baseline)."""

from __future__ import annotations

import re

from app.pipelines.state import ProfileSnapshot
from app.services.match_fit import role_families


def _skills(names: str) -> frozenset[str]:
    return frozenset(name.strip() for name in names.split(","))


_FAMILY_SKILLS: dict[str, frozenset[str]] = {
    "frontend": _skills(
        "react, typescript, javascript, next.js, nextjs, vue, angular, svelte, css, html, "
        "tailwind, tailwind css, redux, graphql"
    ),
    "backend": _skills(
        "python, django, fastapi, flask, node, node.js, nodejs, express, java, spring, go, "
        "golang, ruby, rails, postgresql, postgres, mysql, sql, redis, kafka, c#, .net, php, "
        "laravel, rest, graphql, microservices"
    ),
    "mobile": _skills("swift, kotlin, flutter, react native, ios, android, dart"),
    "data_analysis": _skills(
        "sql, python, power bi, tableau, excel, dbt, looker, pandas, statistics"
    ),
    "data_engineering": _skills(
        "sql, python, airflow, dbt, snowflake, spark, kafka, bigquery, etl, databricks"
    ),
    "ml": _skills(
        "python, pytorch, tensorflow, nlp, mlops, scikit-learn, sklearn, llm, "
        "machine learning, deep learning, computer vision, aws sagemaker"
    ),
    "devops": _skills(
        "kubernetes, terraform, aws, gcp, azure, docker, ci/cd, prometheus, ansible, linux, "
        "helm, grafana"
    ),
}
_FAMILY_SKILLS["fullstack"] = _FAMILY_SKILLS["frontend"] | _FAMILY_SKILLS["backend"]
# What a generic "Software Engineer" target can lean on.
_GENERIC = _FAMILY_SKILLS["fullstack"] | _FAMILY_SKILLS["devops"]


def skills_for_roles(
    profile: ProfileSnapshot, roles: list[str], *, per_role: int = 2
) -> list[list[str]]:
    usage = _usage(profile)
    picked: list[list[str]] = []
    for role in roles:
        families = role_families(role)
        fitting = (
            frozenset().union(*(_FAMILY_SKILLS.get(f, frozenset()) for f in families))
            if families
            else _GENERIC
        )
        scored = sorted(
            enumerate(profile.skills),
            key=lambda item: (
                # Fitting the role first; use only orders within that.
                -(10 * (item[1].lower() in fitting) + usage.get(item[1].lower(), 0)),
                item[0],
            ),
        )
        picked.append([skill for _, skill in scored[:per_role]])
    return picked


def _usage(profile: ProfileSnapshot) -> dict[str, int]:
    """How much each skill shows in the person's own words: the latest job
    counts most, then the next, then the summary."""
    texts = [
        (3, _entry_text(profile.work_history[0]) if profile.work_history else ""),
        (2, _entry_text(profile.work_history[1]) if len(profile.work_history) > 1 else ""),
        (1, " ".join(_entry_text(e) for e in profile.work_history[2:])),
        (1, profile.summary or ""),
    ]
    usage: dict[str, int] = {}
    for skill in profile.skills:
        pattern = re.compile(rf"(?<![\w+#.]){re.escape(skill.lower())}(?![\w+#])")
        usage[skill.lower()] = sum(weight for weight, text in texts if pattern.search(text.lower()))
    return usage


def _entry_text(entry: dict) -> str:
    return f"{entry.get('title') or ''} {entry.get('description') or ''}"
