# Job seeker: readiness and the first questions (API side)

How ready a job seeker's profile is to be searched, what to fix first, and the
few questions that make the first search better. It wraps the existing matching
(`pipelines/company_match_graph.py`, `services/match_fit.py`,
`services/matching.py`) and changes none of it, apart from one additive input:
`profiles.stated_years`, read by `match_fit.experience_years` only when no dated
job gives the years.

Off unless `INROAD_JOB_SEEKER_READINESS_ENABLED=true`: its routes answer 404.

## What it knows

`core/readiness.py` scores the profile from what the match code reads:

| Tier | Facts |
|---|---|
| Required to search | target roles, a work preference, a place (location, or regions for someone who relocates) |
| Sharpens | skills (3 or more), years of experience |
| Strengthens | projects, summary, education, GitHub, LinkedIn, portfolio |

Points are in `POINTS` (they add up to 100). A fact that does not apply to a
person (regions for someone who does not relocate) is left out of their total.
Levels: `not_ready` (a required fact is missing), `basic` under 60, `good`
under 85, `strong`. The points are a first version, tuned against
`evals/matching`.

## The questions

`core/questions.py` picks at most three data questions from the gaps, required
facts first, and recomputes them from the profile each time, so an answer or a
resume uploaded meanwhile changes what is asked next. How they are asked depends
on what we already know (`background`):

| Background | Meaning | What is asked |
|---|---|---|
| `resume` | jobs, education or projects are on the profile | Questions build on it ("Your resume shows Backend Engineer..."), past titles are suggested, years are asked only when the jobs have no dates, and where and how they can work is always asked |
| `links` | no background, but a GitHub, LinkedIn or website link | An offer to add a resume, then the basics |
| `none` | nothing yet | An offer to import a resume or link first, then the basics |

The import offer does not count toward the three. A full profile gets none.

## Routes

Under `/api/goals/{goal_id}/job-seeker/readiness` (`journeys/job_seeker/readiness_routes.py`):

| Call | What it does |
|---|---|
| `GET ""` | Score, level, `background`, gaps, the top three next actions and the questions to ask now |
| `POST /answers` | Saves the answers given (partial is fine) into the profile and returns readiness again, with the questions recomputed |

Answers are checked as the profile form checks them. The profile is the one
source of truth: a resume, the signup lookup, the profile form and these
answers all land in it.

## Where things live

| Folder | Holds |
|---|---|
| `core/` | Pure rules: readiness and the question choice. No database, no network |
| `services/` | Loads the profile, builds the answer, saves answers |
| `schemas/` | What the routes accept and return |

Tests: `tests/job_seeker/`.
