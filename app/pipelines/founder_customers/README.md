# Founder finding customers (api side)

Starts a run for one product of a founder's goal, sends the search to `introlee-sourcing`,
waits for it, and saves one result with competitors and customers. All the searching happens in
`introlee-sourcing/app/pipelines/founder_customers/`; its README lists the steps.

## The path of a run

| # | What happens | File |
|---|---|---|
| 1 | The product is saved as a row of the goal, checked by `journeys/founder/schemas.py` | `POST` or `PUT .../founder/products`, `db/founder_products.py` |
| 2 | A run is created with its own copy of the product, and its job is queued | `journeys/founder/`, `services/founder_runs.py`, `jobs/find_customers.py` |
| 3 | The brief is sent, with no user details in it | `graph/send_search_brief.py`, `services/founder_search.py` |
| 4 | The graph waits until the search is finished | `graph/wait_for_search.py` |
| 5 | A person to write to is named at the best customers | `graph/find_buyers.py`, `services/buyers.py` |
| 6 | The named people's emails are looked up | `graph/find_emails.py`, `services/emails.py` |
| 7 | The result is saved and the run is marked done | `graph/save_result.py` |

`graph/build.py` puts 3 to 7 in order.

While the run goes, each read of sourcing's search keeps the customers found
so far in Redis (`services/live_customers.py`), and once the search is done its
whole list, while people and emails are found. Reading the run shows them
first, as the newest search, until the result is saved; a failed run never
shows them. They are not listed in `searches` until the search finishes.

Because the numbers move, the Write button sends the company key
(`customer_key`) with the run id, and `start_contact` matches the company by
that key in the named run's list or the product's latest one. A name alone is
used only when no other customer has it. A rank alone is refused (409
`founder_customer_list_changed`) unless both lists agree on it and neither is
still changing. Saving the result refreshes contacts started meanwhile, so
they get the buyer and email found after the first read.

## The endpoints

| Call | What it does |
|---|---|
All under `/api/goals/{goal_id}/founder/products`:

| Call | What it does |
|---|---|
| `GET ""`, `POST ""` | The goal's products (up to 10), or adds one |
| `GET`, `PUT`, `DELETE /{product_id}` | One product: read, replace its details, remove it |
| `POST /{product_id}/customers` | Starts a search for the product, or returns the one already running |
| `GET /{product_id}/customers/latest` | The newest search: its status, competitors and customers |
| `GET /{product_id}/customers/{run_id}` | One search |
| `POST /{product_id}/product-read` | Reads the founder's website (run kind `founder_product_read`) |
| `GET /{product_id}/product-read/latest` | The newest read and the rows it suggests |

A product's runs carry its id in `pipeline_runs.subject`, so two products of
one goal never share a search. Onboarding saves the first product on
`goals.intent`; the first product list turns it into a product row.

A product can exist before it is complete. Starting a search then
answers 422 `founder_product_incomplete` and names the missing parts.

## How a person is named

1. Sourcing already collected the people of every company and place it
   checked (its step 6) and its one AI call chose the person to write to. It
   returns only `buyer_id` and `people_found`: never a name or an email. This
   service starts no people run.
2. `services/buyers.py` takes the best 25 customers with `people_found` (two
   at a time, sourcing allows 30 reads a minute) and reads their people back.
   The person whose id is `buyer_id` is used. If there is no `buyer_id`, or
   the person is gone, `services/buyer_match.py` chooses by the founder's
   buyer titles: the same title first, then whoever leads that team, then the
   boss. Board members, advisors and junior staff are never picked.
3. The best route wins: the person's own email if the site shows it, their
   profile link, the company's general inbox, then what sourcing already found.

A contact is a bonus. If a lookup fails or takes too long (150 seconds in
all), the customer stays and a note says how many could not be checked. All
limits are in `BuyerPolicy`.

The result's `removed` counts include `over_the_limit`: good customers cut only
because there were already 20 of their kind to show (default 0 in old results).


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

## How a founder writes to a customer

| Call, under `/api/goals/{goal_id}/founder` | What it does |
|---|---|
| `POST /products/{product_id}/outreach` | Saves one customer of a run as a person to write to. Asking again returns the same one |
| `GET /outreach` | Every customer the founder started to write to, with the message's status |
| `PATCH /outreach/{person_id}` | An email address the founder typed, kept as unverified |

1. `services/outreach_contacts.py` turns the customer into a `people` row and a
   `founder_contacts` row, which keeps a copy of the customer, so a newer
   search never takes the message's facts away.
2. The shared outreach feature (`app/services/outreach.py`) does the drafting,
   sending, follow-ups and reply tracking.
3. `app/services/outreach_founder.py` puts the facts together: the product,
   the customer's own home page (read once, kept in `founder_contacts.site`)
   and what was found about them. It checks every draft in code: no pasted
   lines, claims, adverts or numbers that are not in the facts. Three tries,
   then it fails and nothing is saved.

4. When a result is saved, `jobs/write_ahead.py` writes the first message to
   the run's best 3 customers the founder has not started on
   (`services/write_ahead.py`). The text and the site it read wait in Redis
   (`app/services/outreach_founder_ready.py`), never as a draft. Opening the
   writer then saves that text at once instead of calling the model, if the
   facts are still the same and it passes the checks; it is used once.
   Each message gets one model call (at most 3 a search), and while one is
   being written a Redis mark makes the writer wait for it instead of writing
   it again.

A running search can renumber its customers, so `POST .../outreach` also takes
the customer's `name`; when sent, it picks the customer if the rank moved.

Nothing is sent by itself.

## What is in each folder

| Folder | Holds |
|---|---|
| `services/` | Runs, the brief, and the client for the search (`search_client.py`) |
| `graph/` | The LangGraph steps |
| `jobs/` | The background job |
| `models/`, `db/` | The products, results and contacts tables and the queries on them |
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
suggested rows in `founder_results` under the run's id. The product does not
change: the founder uses the rows on the Your product page, which saves them
with `PUT .../founder/products/{product_id}`.
