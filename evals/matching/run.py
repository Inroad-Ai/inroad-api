"""Runs the matching eval against the local validation stack and scores it.

    inroad-docs/local/introlee-local.sh eval run [--profiles a,b] [--timeout 600]
    inroad-docs/local/introlee-local.sh eval report <run dir>

`run` creates a fresh eval user per profile (so no earlier match's saved
companies are excluded), saves the profile through the same service as
onboarding, starts the match through the same enqueue path as the product,
waits for it, and records what happened. Profiles run one after another, so
one match's timings are not another's queue wait. New companies are added
to the labels with blank marks; mark them, then `report` rescores the run
without running it again."""

from __future__ import annotations

import argparse
import asyncio
import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit
from uuid import UUID

from arq.connections import RedisSettings

from app.core.arq_pool import shutdown_arq_pool, startup_arq_pool
from app.core.settings import settings
from app.db import companies as companies_db
from app.db import pipeline_run as pipeline_run_db
from app.db import pipeline_step as pipeline_step_db
from app.db import users as users_db
from app.db.session import async_session_factory
from app.models.pipeline_run import PipelineRun
from app.schemas.company import CompanySort
from app.services import matching as matching_service
from app.services import profile as profile_service
from evals.matching.eval_set import (
    CompanyLabel,
    EvalProfile,
    Labels,
    load_labels,
    load_profiles,
    save_labels,
)
from evals.matching.report import Observation, render_markdown, score, summarize

VALIDATION = {"database": "inroad_api_validation", "redis_db": 10, "queue": "arq:queue-validation"}
RUNS_DIR = Path.home() / ".inroad-local" / "validation" / "evals"
POLL_SECONDS = 1.0


def refusals() -> list[str]:
    """Never against anything but the validation profile's own database and
    queue: eval users and their matches must not land in dev."""
    problems = []
    url = urlsplit(settings.database_url)
    if url.hostname not in ("localhost", "127.0.0.1"):
        problems.append("database host is not local")
    if url.path.lstrip("/") != VALIDATION["database"]:
        problems.append(f"DATABASE_URL must name {VALIDATION['database']}")
    if RedisSettings.from_dsn(settings.redis_url).database != VALIDATION["redis_db"]:
        problems.append(f"REDIS_URL must select DB {VALIDATION['redis_db']}")
    if settings.arq_queue_name != VALIDATION["queue"]:
        problems.append(f"INROAD_ARQ_QUEUE_NAME must be {VALIDATION['queue']}")
    return problems


async def run_profile(profile: EvalProfile, *, tag: str, timeout: float) -> Observation:
    async with async_session_factory() as db:
        user = await users_db.create_user(
            db, email=f"eval+{profile.id}+{tag}@example.com", email_verified=True
        )
        # Plain ids: _wait expires the session's objects on every poll.
        user_id = user.id
        await profile_service.save_profile(db, user_id=user_id, data=profile.to_upsert())
        started = await matching_service.start_match_run(db, user_id=user_id)
        run = await _wait(db, user_id=user_id, run_id=started.id, timeout=timeout)
        steps = await pipeline_step_db.list_steps(db, pipeline_run_id=run.id)
        companies, _ = await companies_db.list_companies(
            db,
            user_id=user_id,
            search=None,
            stage=None,
            sort=CompanySort.created_asc,
            page=1,
            page_size=100,
        )
    return {
        "profile_id": profile.id,
        "location_rule": profile.location_rule(),
        "run_id": str(run.id),
        "status": run.status,
        "error_code": run.error_code,
        "created_at": _iso(run.created_at),
        "started_at": _iso(run.started_at),
        "finished_at": _iso(run.finished_at),
        "steps": [
            {
                "name": step.step_name,
                "status": step.status,
                "started_at": _iso(step.started_at),
                "finished_at": _iso(step.finished_at),
                "output": _trim(step.step_name, step.output or {}),
            }
            for step in steps
        ],
        "companies": [
            {
                "domain": c.domain,
                "created_at": _iso(c.created_at),
                "matched_role_title": c.matched_role_title,
                "matched_role_url": c.matched_role_url,
            }
            for c in companies
        ],
    }


async def _wait(db, *, user_id: UUID, run_id: UUID, timeout: float) -> PipelineRun:
    deadline = asyncio.get_running_loop().time() + timeout
    while True:
        db.expire_all()
        run = await pipeline_run_db.get_pipeline_run(db, user_id=user_id, run_id=run_id)
        if run is None:
            raise RuntimeError(f"match run {run_id} disappeared")
        if run.status not in ("pending", "running"):
            return run
        if asyncio.get_running_loop().time() > deadline:
            return run
        await asyncio.sleep(POLL_SECONDS)


def _trim(step_name: str, output: dict[str, Any]) -> dict[str, Any]:
    """Keeps what the report reads; a full dossier per company is noise here."""
    if step_name == "discover_candidates":
        return {
            "timings": output.get("timings", []),
            "rejected": output.get("rejected", {}),
            "candidates": [
                {"domain": c.get("domain"), "fit_reason": c.get("fit_reason")}
                for c in output.get("candidates", [])
            ],
        }
    if step_name == "research_candidate":
        return (output.get("research_reports") or [{}])[0]
    return output


def write_report(run_dir: Path) -> str:
    observations = json.loads((run_dir / "observations.json").read_text())
    labels = load_labels()
    scores = [score(o, labels) for o in observations]
    summary = summarize(scores)
    to_mark = [
        f"- {o['profile_id']} ({o['location_rule']}): {c['domain']}"
        f" - {c['matched_role_title'] or 'no role title'} {c['matched_role_url'] or ''}".rstrip()
        for o in observations
        for c in o["companies"]
        if not _marked(labels, o["profile_id"], c)
    ]
    markdown = render_markdown(run_dir.name, scores, summary, to_mark)
    (run_dir / "scores.json").write_text(
        json.dumps({"summary": summary, "profiles": scores}, indent=2)
    )
    (run_dir / "report.md").write_text(markdown)
    return markdown


# What the mocked Olostep answers with (RFC 2606): never a real match to mark.
_MOCK_DOMAINS = frozenset({"example.com", "example.net", "example.org"})


def _marked(labels: Labels, profile_id: str, company: dict[str, Any]) -> bool:
    label = labels.get(profile_id, {}).get(company["domain"])
    return label is not None and label.complete and label.applies_to(company["matched_role_title"])


def _add_blank_labels(observations: list[Observation]) -> None:
    """A company matched through a posting other than the marked one gets
    blank marks for that posting; the old marks are replaced."""
    labels = load_labels()
    for o in observations:
        for company in o["companies"]:
            existing = labels.get(o["profile_id"], {}).get(company["domain"])
            if company["domain"] in _MOCK_DOMAINS or (
                existing is not None and existing.applies_to(company["matched_role_title"])
            ):
                continue
            labels.setdefault(o["profile_id"], {})[company["domain"]] = CompanyLabel(
                role_title=company["matched_role_title"]
            )
    save_labels(labels)


async def run(profile_ids: list[str] | None, timeout: float) -> Path:
    profiles = load_profiles()
    if profile_ids:
        unknown = set(profile_ids) - {p.id for p in profiles}
        if unknown:
            raise SystemExit(f"unknown profiles: {sorted(unknown)}")
        profiles = [p for p in profiles if p.id in profile_ids]
    tag = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    run_dir = RUNS_DIR / tag
    run_dir.mkdir(parents=True, mode=0o700)

    await startup_arq_pool()
    observations: list[Observation] = []
    try:
        for profile in profiles:
            print(f"{profile.id}: matching", flush=True)
            observation = await run_profile(profile, tag=tag.lower(), timeout=timeout)
            observations.append(observation)
            (run_dir / "observations.json").write_text(json.dumps(observations, indent=2))
            print(
                f"{profile.id}: {observation['status']}, {len(observation['companies'])} companies",
                flush=True,
            )
    finally:
        await shutdown_arq_pool()
    _add_blank_labels(observations)
    return run_dir


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if value else None


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    commands = parser.add_subparsers(dest="command", required=True)
    run_cmd = commands.add_parser("run")
    run_cmd.add_argument("--profiles", help="comma-separated profile ids (default: all)")
    run_cmd.add_argument("--timeout", type=float, default=600.0, help="seconds per match")
    report_cmd = commands.add_parser("report")
    report_cmd.add_argument("run_dir", type=Path)
    args = parser.parse_args()

    if args.command == "report":
        print(write_report(args.run_dir))
        return
    problems = refusals()
    if problems:
        raise SystemExit("REFUSING TO RUN:\n" + "\n".join(f"  - {p}" for p in problems))
    profile_ids = args.profiles.split(",") if args.profiles else None
    run_dir = asyncio.run(run(profile_ids, args.timeout))
    print(write_report(run_dir))
    print(f"written to {run_dir}")


if __name__ == "__main__":
    main()
