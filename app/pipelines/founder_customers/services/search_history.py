"""Every finished search of one product, read as one list. A new search skips
the customers the founder already has, so each search keeps only what it
found first; reading puts them together, newest search first, and says which
search found what. Pure: no database here."""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

from app.pipelines.founder_customers.schemas.founder import (
    Competitor,
    Customer,
    FounderResultBody,
    Investor,
    InvestorBacking,
    SearchSummary,
)
from app.pipelines.founder_customers.schemas.sourcing import SourcingAlreadyFound
from app.pipelines.founder_customers.services.outreach_contacts import customer_key, host_of

# Sourcing reads at most this many of each, and no text longer than this.
MAX_ALREADY_FOUND = 500
MAX_TEXT = 200


@dataclass(frozen=True)
class FinishedSearch:
    run_id: UUID
    finished_at: datetime | None
    result: FounderResultBody


@dataclass(frozen=True)
class Combined:
    customers: list[Customer]
    competitors: list[Competitor]
    investors: list[Investor]
    searches: list[SearchSummary]


def _name_key(name: str) -> str:
    return re.sub(r"[^a-z0-9]", "", name.casefold())


def combine(searches: Sequence[FinishedSearch]) -> Combined:
    """`searches` newest first. The newest copy of anything found twice wins,
    found_at is when it was first found, and customers are numbered again
    from 1 in this order, so a number names one customer in the whole list.
    Ones still being checked come last."""
    customers: dict[str, Customer] = {}
    competitors: dict[str, Competitor] = {}
    investors: dict[str, Investor] = {}
    for search in searches:
        for customer in sorted(search.result.customers, key=lambda c: c.rank):
            key = customer_key(customer)
            if key in customers:
                kept = customers[key]
                if kept.checking and not customer.checking:
                    # A company an earlier search already decided stays decided.
                    kept = customers[key] = customer.model_copy(
                        update={"found_in": kept.found_in, "found_at": kept.found_at}
                    )
                kept.found_in.append(search.run_id)
                kept.found_at = search.finished_at or kept.found_at
            else:
                customers[key] = customer.model_copy(
                    update={"found_in": [search.run_id], "found_at": search.finished_at}
                )
        for competitor in search.result.competitors:
            key = host_of(competitor.website) or _name_key(competitor.name)
            if key in competitors:
                competitors[key].found_in.append(search.run_id)
            else:
                competitors[key] = competitor.model_copy(update={"found_in": [search.run_id]})
        for investor in search.result.investors:
            key = _name_key(investor.name)
            if key in investors:
                _add_backings(investors[key], investor.backs)
                investors[key].found_in.append(search.run_id)
                if investor.kind == "firm":
                    investors[key].kind = "firm"
            else:
                investors[key] = investor.model_copy(
                    update={"backs": list(investor.backs), "found_in": [search.run_id]}
                )
    # Companies still being checked are numbered last, so decided ones keep theirs.
    ordered = sorted(customers.values(), key=lambda c: c.checking)
    numbered = [c.model_copy(update={"rank": i}) for i, c in enumerate(ordered, 1)]
    return Combined(
        customers=numbered,
        competitors=list(competitors.values()),
        investors=sorted(investors.values(), key=lambda i: -len(i.backs)),
        searches=[
            SearchSummary(
                run_id=s.run_id,
                finished_at=s.finished_at,
                customers=len(s.result.customers),
                competitors=len(s.result.competitors),
                investors=len(s.result.investors),
            )
            for s in searches
        ],
    )


def _add_backings(investor: Investor, backs: list[InvestorBacking]) -> None:
    """One backing per competitor: the newer search's stays."""
    known = {b.competitor.casefold() for b in investor.backs}
    investor.backs.extend(b for b in backs if b.competitor.casefold() not in known)


def already_found(searches: Sequence[FinishedSearch]) -> SourcingAlreadyFound:
    """What a new search must skip: companies' websites, and every customer's
    name (places and communities share hosts such as meetup.com, so they are
    matched by name). Newest first, no repeats, within sourcing's limits."""
    websites: dict[str, None] = {}
    names: dict[str, None] = {}
    for search in searches:
        for customer in search.result.customers:
            url = (customer.url or "").strip()
            if customer.kind == "company" and url and len(url) <= MAX_TEXT:
                websites.setdefault(url)
            name = customer.name.strip()
            # The brief refuses anything that looks like an email address.
            if name and len(name) <= MAX_TEXT and "@" not in name:
                names.setdefault(name)
    return SourcingAlreadyFound(
        websites=list(websites)[:MAX_ALREADY_FOUND], names=list(names)[:MAX_ALREADY_FOUND]
    )
