"""Every finished search of a product read as one list: which search found
what, numbers that name one customer in the whole list, and what a new search
must skip. Pure: no database."""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import uuid4

from app.pipelines.founder_customers.schemas.founder import (
    Competitor,
    Customer,
    FounderResultBody,
    Investor,
    InvestorBacking,
)
from app.pipelines.founder_customers.services.search_history import (
    MAX_ALREADY_FOUND,
    FinishedSearch,
    already_found,
    combine,
)

OLD, NEW = uuid4(), uuid4()
MONDAY = datetime(2026, 12, 21, tzinfo=UTC)
WEDNESDAY = datetime(2026, 12, 23, tzinfo=UTC)


def customer(name: str, url: str | None, rank: int, kind: str = "company") -> Customer:
    return Customer.model_validate(
        {
            "kind": kind,
            "name": name,
            "url": url,
            "customer_type": "devops-teams",
            "why": "Hiring DevOps engineers",
            "rank": rank,
            "proof": [{"quote": "We are hiring", "url": url or "https://news.example/a"}],
            "contact": {"route": "none"},
        }
    )


def backing(competitor: str) -> InvestorBacking:
    return InvestorBacking(competitor=competitor, source="news", url="https://news.example/r")


def search(run_id, finished_at, *, customers=(), competitors=(), investors=()) -> FinishedSearch:
    return FinishedSearch(
        run_id,
        finished_at,
        FounderResultBody(
            customers=list(customers), competitors=list(competitors), investors=list(investors)
        ),
    )


def test_the_newest_search_comes_first_and_numbers_run_through_both():
    combined = combine(
        [
            search(NEW, WEDNESDAY, customers=[customer("Beta", "https://beta.example", 1)]),
            search(
                OLD,
                MONDAY,
                customers=[
                    customer("Gamma", "https://gamma.example", 2),
                    customer("Alpha", "https://alpha.example", 1),
                ],
            ),
        ]
    )

    assert [(c.name, c.rank, c.found_in, c.found_at) for c in combined.customers] == [
        ("Beta", 1, [NEW], WEDNESDAY),
        ("Alpha", 2, [OLD], MONDAY),
        ("Gamma", 3, [OLD], MONDAY),
    ]


def test_a_customer_found_twice_is_listed_once_with_both_searches_and_its_first_date():
    combined = combine(
        [
            search(NEW, WEDNESDAY, customers=[customer("Acme", "https://www.acme.example/", 1)]),
            search(OLD, MONDAY, customers=[customer("Acme", "https://acme.example", 1)]),
        ]
    )

    [acme] = combined.customers
    assert acme.found_in == [NEW, OLD]
    assert acme.found_at == MONDAY


def test_competitors_and_investors_add_up_across_searches():
    firecrawl = Competitor(name="Firecrawl", website="https://firecrawl.dev", about="Scraping")
    oxylabs = Competitor(name="Oxylabs", website="https://oxylabs.io", about="Proxies")
    combined = combine(
        [
            search(
                NEW,
                WEDNESDAY,
                competitors=[firecrawl],
                investors=[Investor(name="Northwind", backs=[backing("Firecrawl")])],
            ),
            search(
                OLD,
                MONDAY,
                competitors=[firecrawl, oxylabs],
                investors=[
                    Investor(name="Northwind", backs=[backing("Oxylabs")]),
                    Investor(name="Bluefield", backs=[backing("Oxylabs")]),
                ],
            ),
        ]
    )

    assert [(c.name, c.found_in) for c in combined.competitors] == [
        ("Firecrawl", [NEW, OLD]),
        ("Oxylabs", [OLD]),
    ]
    northwind = combined.investors[0]
    assert northwind.name == "Northwind" and northwind.found_in == [NEW, OLD]
    assert [b.competitor for b in northwind.backs] == ["Firecrawl", "Oxylabs"]


def test_each_search_is_summed_up_for_the_filter():
    combined = combine(
        [
            search(NEW, WEDNESDAY, customers=[customer("Beta", "https://beta.example", 1)]),
            search(OLD, MONDAY),
        ]
    )

    assert [(s.run_id, s.customers) for s in combined.searches] == [(NEW, 1), (OLD, 0)]


def test_no_finished_search_gives_empty_lists():
    combined = combine([])

    assert combined.customers == [] and combined.searches == []


def test_a_new_search_skips_company_sites_and_every_name():
    skip = already_found(
        [
            search(
                OLD,
                MONDAY,
                customers=[
                    customer("Acme", "https://acme.example", 1),
                    customer("Docker Lahore", "https://meetup.com/docker-lahore", 2, "community"),
                    customer("Corner Shop", None, 3, "place"),
                    customer("ops@acme.example", None, 4, "person"),
                ],
            )
        ]
    )

    assert skip.websites == ["https://acme.example"]
    assert skip.names == ["Acme", "Docker Lahore", "Corner Shop"]


def test_what_a_new_search_skips_stays_within_sourcings_limit():
    many = [customer(f"Company {n}", f"https://c{n}.example", n) for n in range(1, 700)]

    skip = already_found([search(OLD, MONDAY, customers=many)])

    assert len(skip.websites) == len(skip.names) == MAX_ALREADY_FOUND


def test_an_investor_is_an_angel_only_while_no_search_calls_it_a_firm():
    combined = combine(
        [
            search(
                NEW,
                WEDNESDAY,
                investors=[
                    Investor(name="Ana Example", kind="angel", backs=[backing("Firecrawl")])
                ],
            ),
            search(
                OLD, MONDAY, investors=[Investor(name="Ana Example", backs=[backing("Oxylabs")])]
            ),
        ]
    )

    [investor] = combined.investors
    assert investor.kind == "firm"
    alone = [search(NEW, WEDNESDAY, investors=[Investor(name="Bo", kind="angel", backs=[])])]
    assert combine(alone).investors[0].kind == "angel"
