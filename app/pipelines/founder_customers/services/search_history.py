"""Every finished search of one product, read as one list. A new search skips
the customers the founder already has, so each search keeps only what it
found first; reading puts them together, newest search first, and says which
search found what. Pure: no database here."""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime
from uuid import UUID

from app.models.pipeline_run import PipelineRun
from app.pipelines.founder_customers.schemas.founder import (
    Competitor,
    Customer,
    FounderResultBody,
    Investor,
    InvestorBacking,
    SearchSummary,
    SearchTask,
)
from app.pipelines.founder_customers.schemas.sourcing import SourcingAlreadyFound
from app.pipelines.founder_customers.services import search_ask
from app.pipelines.founder_customers.services.outreach_contacts import (
    customer_key,
    host_of,
    key_of,
)

# Sourcing reads at most this many of each, and no text longer than this.
MAX_ALREADY_FOUND = 500
MAX_TEXT = 200


@dataclass(frozen=True)
class FinishedSearch:
    run_id: UUID
    finished_at: datetime | None
    result: FounderResultBody
    task: SearchTask = "all"
    # For a check: the key of every company it was asked about, by its name key.
    asked: dict[str, str] = field(default_factory=dict)
    # It ended by itself, so a company it was asked about and left out is no fit.
    decided: bool = False


@dataclass(frozen=True)
class Combined:
    customers: list[Customer]
    competitors: list[Competitor]
    investors: list[Investor]
    searches: list[SearchSummary]


def _name_key(name: str) -> str:
    return re.sub(r"[^a-z0-9]", "", name.casefold())


def of_run(run: PipelineRun, result: FounderResultBody) -> FinishedSearch:
    ask = search_ask.stored(run.params)
    return FinishedSearch(
        run.id,
        run.finished_at if run.status == "completed" else None,
        result,
        task=ask.task,
        asked={_name_key(c.name): key_of(c.kind, c.name, c.url) for c in ask.check},
        # A stopped search has an error code too, and decided only part of them.
        decided=run.status == "completed" and run.error_code is None,
    )


def _key_in(search: FinishedSearch, customer: Customer) -> str:
    """The key the list knows it by: a check may read a company at a new address."""
    key = customer_key(customer)
    if key in search.asked.values():
        return key
    return search.asked.get(_name_key(customer.name), key)


# What a check does not look up again, so the search that found it still says it.
_KEPT_FROM_BEFORE = ("url", "found_by", "found_with", "address", "phone", "funding", "tags")


def _with_what_was_known(new: Customer, old: Customer) -> Customer:
    known = {name: getattr(old, name) for name in _KEPT_FROM_BEFORE if getattr(old, name)}
    # Its website names the company everywhere else, so it stays as it was.
    kept = {k: v for k, v in known.items() if k == "url" or not getattr(new, k)}
    return new.model_copy(update=kept)


def _settled(customer: Customer) -> int:
    """0: still being checked. 1: found, nobody checked it. 2: decided."""
    return 0 if customer.checking else 1 + customer.checked


def combine(searches: Sequence[FinishedSearch]) -> Combined:
    """`searches` newest first. The newest copy of anything found twice wins,
    found_at is when it was first found, and customers are numbered again
    from 1 in this order, so a number names one customer in the whole list.
    Ones still being checked come last, after the ones nobody checked. A check
    replaces the copies it was asked about, and drops the ones it found no fit."""
    customers: dict[str, Customer] = {}
    competitors: dict[str, Competitor] = {}
    investors: dict[str, Investor] = {}
    # Keys a check decided about: no fit, or taken from its result.
    no_fit: set[str] = set()
    rechecked: set[str] = set()
    for search in searches:
        keys = {_key_in(search, c) for c in search.result.customers}
        for customer in sorted(search.result.customers, key=lambda c: c.rank):
            key = _key_in(search, customer)
            if key in no_fit:
                continue
            if key in customers:
                kept = customers[key]
                if _settled(customer) > _settled(kept):
                    # A company an earlier search already decided stays decided.
                    kept = customers[key] = customer.model_copy(
                        update={"found_in": kept.found_in, "found_at": kept.found_at}
                    )
                elif key in rechecked:
                    kept = customers[key] = _with_what_was_known(kept, customer)
                kept.found_in.append(search.run_id)
                kept.found_at = search.finished_at or kept.found_at
            else:
                customers[key] = customer.model_copy(
                    update={"found_in": [search.run_id], "found_at": search.finished_at}
                )
                if key in search.asked.values():
                    rechecked.add(key)
        if search.task == "check" and search.decided:
            no_fit.update(set(search.asked.values()) - keys)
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
    ordered = sorted(customers.values(), key=lambda c: (c.checking, not c.checked))
    numbered = [c.model_copy(update={"rank": i}) for i, c in enumerate(ordered, 1)]
    return Combined(
        customers=numbered,
        competitors=list(competitors.values()),
        investors=sorted(investors.values(), key=lambda i: -len(i.backs)),
        searches=[
            SearchSummary(
                run_id=s.run_id,
                finished_at=s.finished_at,
                task=s.task,
                customers=len(s.result.decided()),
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
