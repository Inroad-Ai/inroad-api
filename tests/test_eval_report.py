from evals.matching.eval_set import CompanyLabel
from evals.matching.report import render_markdown, score, summarize

T0 = "2026-10-31T10:00:00+00:00"


def _at(seconds: float) -> str:
    return f"2026-10-31T10:{int(seconds // 60):02d}:{seconds % 60:06.3f}+00:00"


def _observation(profile_id: str = "p", **overrides) -> dict:
    return {
        "profile_id": profile_id,
        "location_rule": "remote and open to candidates in Pakistan",
        "status": "completed",
        "error_code": None,
        "created_at": T0,
        "started_at": _at(1),
        "finished_at": _at(70),
        "steps": [
            {
                "name": "discover_candidates",
                "status": "succeeded",
                "started_at": _at(1),
                "finished_at": _at(31),
                "output": {
                    "timings": [
                        {"stage": "sourcing_discovery", "ms": 30000},
                        {"stage": "sourcing.queue", "ms": 4000},
                        {
                            "stage": "sourcing.search",
                            "kind": "query",
                            "outcome": "live",
                            "ms": 5000,
                        },
                        {
                            "stage": "sourcing.search",
                            "kind": "query",
                            "outcome": "cache_hit",
                            "ms": 2,
                        },
                        {
                            "stage": "sourcing.search",
                            "kind": "resolve",
                            "outcome": "live",
                            "ms": 6000,
                        },
                        {"stage": "sourcing.queries", "ms": 5002},
                        {"stage": "sourcing.resolve", "ms": 6000},
                    ]
                },
            },
            {
                "name": "research_candidate",
                "status": "succeeded",
                "started_at": _at(31),
                "finished_at": _at(68),
                "output": {
                    "domain": "acme.com",
                    "elapsed_ms": 37000,
                    "stage_ms": {"research_queue": 9000},
                    "research_reused": False,
                    "provider_usage": [{"provider": "olostep", "requests": 2}],
                },
            },
        ],
        "companies": [
            {"domain": "acme.com", "created_at": _at(69), "matched_role_title": "Backend Engineer"},
            {"domain": "beta.com", "created_at": _at(69.5), "matched_role_title": None},
        ],
        **overrides,
    }


GOOD = CompanyLabel(
    domain_correct=True, role_relevant=True, location_fits=True, seniority_fits=True
)
WRONG_PLACE = GOOD.model_copy(update={"location_fits": False})


def test_score_reads_timings_calls_and_marks():
    s = score(_observation(), {"p": {"acme.com": GOOD, "beta.com": CompanyLabel()}})

    assert (s["api_queue_ms"], s["first_company_ms"], s["total_ms"]) == (1000, 69000, 70000)
    assert (s["discovery_ms"], s["sourcing_queue_ms"]) == (30000, 4000)
    assert s["searches"] == {"live": 2, "cache_hit": 1}
    assert (s["search_ms_sum"], s["search_ms_max"]) == (11002, 6000)
    assert (s["research_ms_max"], s["research_queue_ms_max"]) == (37000, 9000)
    # 2 live searches + 2 research requests; cache hits cost nothing.
    assert s["olostep_calls"] == 4
    assert (s["marked"], s["unmarked"], s["good"]) == (1, 1, 1)


def test_summary_precision_and_rates_count_only_fully_marked_companies():
    labels = {"a": {"acme.com": GOOD, "beta.com": WRONG_PLACE}, "b": {}}
    scores = [score(_observation("a"), labels), score(_observation("b"), labels)]
    summary = summarize(scores)

    assert summary["marked"] == 2 and summary["precision"] == 0.5
    assert summary["location_fits_rate"] == 0.5 and summary["domain_correct_rate"] == 1.0
    assert summary["first_company_ms_p50"] == 69000 and summary["olostep_calls"] == 8


def test_a_failed_run_with_nothing_saved_still_scores():
    failed = _observation(
        status="failed", error_code="sourcing_unavailable", steps=[], companies=[]
    )
    s = score(failed, {})
    assert s["first_company_ms"] is None and s["olostep_calls"] == 0
    summary = summarize([s])
    assert summary["failed"] == 1 and summary["precision"] is None


def test_failed_research_is_counted_not_crashed_on():
    observation = _observation()
    observation["steps"].append(
        {
            "name": "research_candidate",
            "status": "succeeded",
            "started_at": _at(31),
            "finished_at": _at(40),
            "output": {"domain": None, "stage_ms": None, "provider_usage": None},
        }
    )
    s = score(observation, {})
    assert s["research_failed"] == 1 and s["research_ms_max"] == 37000


def test_markdown_lists_what_still_needs_marking():
    s = score(_observation(), {})
    text = render_markdown("run-1", [s], summarize([s]), ["- p: acme.com - Backend Engineer"])
    assert "| First company | 69.0s | 69.0s |" in text
    assert "## To mark" in text and "acme.com" in text


def test_marks_for_another_posting_of_the_same_company_do_not_count():
    stale = GOOD.model_copy(update={"role_title": "Technical Support Engineer II"})
    s = score(_observation(), {"p": {"acme.com": stale}})
    assert (s["marked"], s["unmarked"]) == (0, 2)
    current = GOOD.model_copy(update={"role_title": "Backend Engineer"})
    assert score(_observation(), {"p": {"acme.com": current}})["good"] == 1
