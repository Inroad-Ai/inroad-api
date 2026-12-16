# Founder finding customers (api side)

Starts a run for a founder's goal, sends the search to `inroad-sourcing`,
waits for it, and saves one result with competitors and customers. All the searching happens in
`inroad-sourcing/app/pipelines/founder_customers/`; its README lists the steps.

## The path of a run

| # | What happens | File |
|---|---|---|
| 1 | The product is saved on the goal, all at once or part by part | `POST` or `PATCH /api/goals`, checked by `journeys/founder/schemas.py` |
| 2 | A run is created with its own copy of the product, and its job is queued | `journeys/founder/`, `services/founder_runs.py`, `jobs/find_customers.py` |
| 3 | The brief is sent, with no user details in it | `graph/send_search_brief.py`, `services/founder_search.py` |
| 4 | The graph waits until the search is finished | `graph/wait_for_search.py` |
| 5 | A person to write to is named at the best customers | `graph/find_buyers.py`, `services/buyers.py` |
| 6 | The named people's emails are looked up | `graph/find_emails.py`, `services/emails.py` |
| 7 | The result is saved and the run is marked done | `graph/save_result.py` |

`graph/build.py` puts 3 to 7 in order.

## The endpoints

| Call | What it does |
|---|---|
| `POST /api/goals/{goal_id}/founder/customers` | Starts a search for the goal's product, or returns the one already running |
| `GET /api/goals/{goal_id}/founder/customers/latest` | The newest search: its status, competitors and customers |
| `GET /api/goals/{goal_id}/founder/customers/{run_id}` | One search |
| `POST /api/goals/{goal_id}/founder/product-read` | Reads the founder's website (run kind `founder_product_read`) |
| `GET /api/goals/{goal_id}/founder/product-read/latest` | The newest read and the rows it suggests |

A goal can exist before its product is complete. Starting a search then
answers 422 `founder_product_incomplete` and names the missing parts.

## How a person is named

1. `services/buyers.py` takes the best 10 companies and places that have their
   own website, and asks sourcing's people collector who each site lists. A
   site read in the last 14 days is not read again.
2. `services/buyer_match.py` compares titles with the founder's buyer titles:
   the same title first, then whoever leads that team, then the boss. Board
   members, advisors and junior staff are never picked.
3. The best route wins: the person's own email if the site shows it, their
   profile link, the company's general inbox, then what sourcing already found.

A contact is a bonus. If a lookup fails or takes too long (150 seconds in
all), the customer stays and a note says how many could not be checked. All
limits are in `BuyerPolicy`.

## How an email is found

1. `services/emails.py` takes the people named above who have no address of
   their own yet. Nobody named, or no account connected: nothing is asked.
2. `services/email_finder.py` asks the founder's own Apollo account, then
   Hunter, and stops at the first verified address. The calls, the encrypted
   keys, the monthly cap and the memory of misses are the shared ones in
   `app/services/connectors/`.
3. The email gets a status: `verified`, `risky` (it may bounce, or it is at
   another company's domain) or `not_found`. `found_by` says who answered.

The company's published inbox stays when the person's address is only risky.
A person who told Hunter to stop using their data (its 451 answer) is not
named. An account that refuses (bad key, no credits) is asked once, and a
note tells the founder. The limits are in `EmailPolicy`; a new email provider
is one line in `PROVIDERS`.

## What is in each folder

| Folder | Holds |
|---|---|
| `services/` | Runs, the brief, and the client for the search (`search_client.py`) |
| `graph/` | The LangGraph steps |
| `jobs/` | The background job |
| `models/`, `db/` | The results table and the queries on it |
| `schemas/` | `founder.py` is what the browser sends and gets, `sourcing.py` is what sourcing sends back |
| `core/` | Error codes and messages |

## Rules for this folder

- Code only this pipeline uses lives here. No other pipeline imports from it.
- Code others use too (auth, pipeline runs, the base `SourcingClient`) stays
  where it is and is imported.

`app/journeys/founder/` plugs the pipeline in: the spec, the goal's product
fields and the HTTP routes. Other than that there is only wiring outside this
folder: `app/journeys/registry.py`, `app/jobs/timeouts.py`,
`app/models/__init__.py`, settings, rate limits and the migration.

Tests: `tests/founder_customers/`.

## Read my site

`services/product_reads.py` and `jobs/read_product.py` send the website, and
nothing else, to sourcing's `/v1/product-reads`, wait for it and keep the
suggested rows in `founder_results` under the run's id. The product on the
goal does not change: the founder uses the rows on the Your product page,
which saves them with the usual `PATCH /api/goals/{id}`.
