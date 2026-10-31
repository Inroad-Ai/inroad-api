"""Scores one eval run: per-profile timings, Olostep calls and the marks on
the companies it saved, then p50/p90 across profiles. Pure: it reads the
observations the runner wrote and the labels, nothing else."""

from __future__ import annotations

from datetime import datetime
from statistics import median
from typing import Any

from evals.matching.eval_set import LABEL_FIELDS, Labels

# One observation per profile, as written by run.py:
# {profile_id, location_rule, status, error_code, created_at, started_at,
#  finished_at, steps: [{name, status, started_at, finished_at, output}],
#  companies: [{domain, created_at, matched_role_title, matched_role_url}]}
Observation = dict[str, Any]


def score(observation: Observation, labels: Labels) -> dict[str, Any]:
    o = observation
    steps = o["steps"]
    discover = next((s for s in steps if s["name"] == "discover_candidates"), None)
    timings = (discover or {}).get("output", {}).get("timings", [])
    searches = [t for t in timings if t["stage"] == "sourcing.search"]
    research_steps = [s["output"] for s in steps if s["name"] == "research_candidate"]
    # A candidate whose research failed has a step with no dossier.
    research = [r for r in research_steps if r and r.get("domain")]
    company_times = [c["created_at"] for c in o["companies"]]
    marks = labels.get(o["profile_id"], {})
    marked = [
        marks[c["domain"]]
        for c in o["companies"]
        if c["domain"] in marks and marks[c["domain"]].applies_to(c.get("matched_role_title"))
    ]
    complete = [m for m in marked if m.complete]

    return {
        "profile_id": o["profile_id"],
        "status": o["status"],
        "error_code": o.get("error_code"),
        "companies": len(o["companies"]),
        "api_queue_ms": _between(o["created_at"], o["started_at"]),
        "first_company_ms": _between(o["created_at"], min(company_times, default=None)),
        "total_ms": _between(o["created_at"], o["finished_at"]),
        "discovery_ms": _step_ms(discover),
        "sourcing_queue_ms": _stage_ms(timings, "sourcing.queue"),
        "sourcing_queries_ms": _stage_ms(timings, "sourcing.queries"),
        "sourcing_resolve_ms": _stage_ms(timings, "sourcing.resolve"),
        "searches": _count_by(searches, "outcome"),
        "search_ms_sum": sum(t["ms"] for t in searches),
        "search_ms_max": max((t["ms"] for t in searches), default=None),
        "research_queue_ms_max": _max_stage(research, "research_queue"),
        "research_ms_max": max((r.get("elapsed_ms") or 0 for r in research), default=None),
        "research_reused": sum(1 for r in research if r.get("research_reused")),
        "research_failed": len(research_steps) - len(research),
        "olostep_calls": sum(1 for t in searches if t.get("outcome") == "live")
        + sum(_olostep_requests(r) for r in research),
        "rejected": (discover or {}).get("output", {}).get("rejected", {}),
        "marked": len(complete),
        "unmarked": len(o["companies"]) - len(complete),
        "good": sum(1 for m in complete if m.good),
        **{f"{f}_yes": sum(1 for m in complete if getattr(m, f)) for f in LABEL_FIELDS},
    }


def summarize(scores: list[dict[str, Any]]) -> dict[str, Any]:
    marked = sum(s["marked"] for s in scores)
    rejected: dict[str, int] = {}
    for s in scores:
        for reason, count in s.get("rejected", {}).items():
            rejected[reason] = rejected.get(reason, 0) + count
    summary: dict[str, Any] = {
        "rejected": dict(sorted(rejected.items(), key=lambda item: -item[1])),
        "profiles": len(scores),
        "failed": sum(1 for s in scores if s["status"] != "completed"),
        "companies": sum(s["companies"] for s in scores),
        "olostep_calls": sum(s["olostep_calls"] for s in scores),
        "marked": marked,
        "precision": _ratio(sum(s["good"] for s in scores), marked),
        **{f"{f}_rate": _ratio(sum(s[f"{f}_yes"] for s in scores), marked) for f in LABEL_FIELDS},
    }
    for key in ("first_company_ms", "total_ms", "discovery_ms", "sourcing_queue_ms"):
        values = sorted(s[key] for s in scores if s[key] is not None)
        summary[f"{key}_p50"] = round(median(values)) if values else None
        summary[f"{key}_p90"] = _p90(values)
    return summary


def render_markdown(
    run_name: str, scores: list[dict[str, Any]], summary: dict[str, Any], to_mark: list[str]
) -> str:
    lines = [
        f"# Matching eval {run_name}",
        "",
        "| | p50 | p90 |",
        "|---|---|---|",
        *(
            f"| {label} | {_s(summary[key + '_p50'])} | {_s(summary[key + '_p90'])} |"
            for label, key in (
                ("First company", "first_company_ms"),
                ("All companies", "total_ms"),
                ("Discovery step", "discovery_ms"),
                ("Sourcing queue", "sourcing_queue_ms"),
            )
        ),
        "",
        f"Profiles {summary['profiles']} ({summary['failed']} failed), companies "
        f"{summary['companies']}, Olostep calls {summary['olostep_calls']}, marked "
        f"{summary['marked']}, precision {_pct(summary['precision'])}, domain correct "
        f"{_pct(summary['domain_correct_rate'])}, location fits "
        f"{_pct(summary['location_fits_rate'])}.",
        "",
        "Dropped: "
        + (
            ", ".join(f"{reason} {count}" for reason, count in summary["rejected"].items())
            or "none"
        )
        + ".",
        "",
        "| Profile | Status | Cos | First | All | Discovery | Src queue | Searches"
        " (sum / max) | Research max (queue) | Olostep | Good / marked |",
        "|---|---|---|---|---|---|---|---|---|---|---|",
    ]
    for s in scores:
        outcomes = ", ".join(f"{k} {v}" for k, v in sorted(s["searches"].items())) or "none"
        lines.append(
            f"| {s['profile_id']} | {s['status']}{' ' + s['error_code'] if s['error_code'] else ''}"
            f" | {s['companies']} | {_s(s['first_company_ms'])} | {_s(s['total_ms'])}"
            f" | {_s(s['discovery_ms'])} | {_s(s['sourcing_queue_ms'])}"
            f" | {outcomes} ({_s(s['search_ms_sum'])} / {_s(s['search_ms_max'])})"
            f" | {_s(s['research_ms_max'])} ({_s(s['research_queue_ms_max'])})"
            f" | {s['olostep_calls']} | {s['good']} / {s['marked']} |"
        )
    if to_mark:
        lines += ["", "## To mark", "", *to_mark]
    return "\n".join(lines) + "\n"


def _between(start: str | None, end: str | None) -> int | None:
    if not start or not end:
        return None
    return round(
        (datetime.fromisoformat(end) - datetime.fromisoformat(start)).total_seconds() * 1000
    )


def _step_ms(step: dict[str, Any] | None) -> int | None:
    return _between(step["started_at"], step["finished_at"]) if step else None


def _stage_ms(timings: list[dict[str, Any]], stage: str) -> int | None:
    return next((t["ms"] for t in timings if t["stage"] == stage), None)


def _max_stage(research: list[dict[str, Any]], key: str) -> int | None:
    values = [(r.get("stage_ms") or {}).get(key) for r in research]
    return max((v for v in values if v is not None), default=None)


def _olostep_requests(research: dict[str, Any]) -> int:
    usage = research.get("provider_usage") or []
    return sum(u["requests"] for u in usage if u["provider"] == "olostep")


def _count_by(items: list[dict[str, Any]], key: str) -> dict[str, int]:
    counts: dict[str, int] = {}
    for item in items:
        counts[str(item.get(key))] = counts.get(str(item.get(key)), 0) + 1
    return counts


def _p90(values: list[int]) -> int | None:
    return values[min(len(values) - 1, round(0.9 * (len(values) - 1)))] if values else None


def _ratio(part: int, whole: int) -> float | None:
    return part / whole if whole else None


def _pct(value: float | None) -> str:
    return "n/a" if value is None else f"{value:.0%}"


def _s(ms: int | None) -> str:
    return "-" if ms is None else f"{ms / 1000:.1f}s"
