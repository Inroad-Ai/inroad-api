"""What one search is for: everything, more competitors, who funds the known
ones, or a decision about companies nobody checked. The run keeps what was
asked, so a list that changes meanwhile never changes the search."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.db import pipeline_run as pipeline_run_db
from app.pipelines.founder_customers.core.errors import FounderRunNotFound, NothingToSearch
from app.pipelines.founder_customers.schemas.founder import (
    Competitor,
    Customer,
    FounderResultBody,
    FounderRun,
    Proof,
    SearchTask,
)
from app.pipelines.founder_customers.schemas.search_controls import EMAIL_IN_TEXT
from app.pipelines.founder_customers.schemas.sourcing import (
    SourcingAsk,
    SourcingCompany,
    SourcingKnownCompetitor,
)
from app.pipelines.founder_customers.services import founder_checks, rule_asks

# Sourcing reads no more than this of each.
MAX_CHECK = 20
MAX_KNOWN = 100
_MAX_PROOFS = 3
_SHORT, _LONG = 200, 500


def _clean(text: str | None, limit: int) -> str:
    """Sourcing refuses a brief with an email address anywhere in it."""
    text = (text or "").strip()
    return "" if EMAIL_IN_TEXT.search(text) else text[:limit]


def _company(customer: Customer) -> SourcingCompany | None:
    name = _clean(customer.name, _SHORT)
    if not name:
        return None
    return SourcingCompany(
        kind=customer.kind,
        name=name,
        url=_clean(customer.url, _LONG) or None,
        customer_type=customer.customer_type[:40],
        why=_clean(customer.why, _LONG),
        proof=[
            Proof(quote=p.quote, url=p.url, date=p.date)
            for p in customer.proof
            if not EMAIL_IN_TEXT.search(f"{p.quote} {p.url}")
        ][:_MAX_PROOFS],
    )


def _known(competitors: Sequence[Competitor]) -> list[SourcingKnownCompetitor]:
    known = (
        SourcingKnownCompetitor(
            name=_clean(c.name, _SHORT),
            website=_clean(c.website, _SHORT),
            about=_clean(c.about, _LONG),
        )
        for c in competitors
    )
    return [c for c in known if c.name and c.website][:MAX_KNOWN]


def unchecked(view: FounderRun) -> list[Customer]:
    """Best ranked first."""
    waiting = [c for c in view.customers if not c.checked and not c.checking]
    return sorted(waiting, key=lambda customer: customer.rank)


def _without_investor_first(view: FounderRun) -> list[Competitor]:
    """Sourcing looks up only the first few, so the ones we know least about lead."""
    backed = {b.competitor.casefold() for investor in view.investors for b in investor.backs}
    return sorted(view.competitors, key=lambda c: c.name.casefold() in backed)


def ask_for(task: SearchTask, view: FounderRun) -> SourcingAsk:
    """`view` is the product's whole list as it reads now."""
    if task == "competitors":
        return SourcingAsk(task=task, known_competitors=_known(view.competitors))
    if task == "investors":
        known = _known(_without_investor_first(view))
        if not known:
            raise NothingToSearch("Find your competitors first. Investors are found through them.")
        return SourcingAsk(task=task, known_competitors=known)
    if task == "check":
        companies = [c for each in unchecked(view)[:MAX_CHECK] if (c := _company(each))]
        if not companies:
            raise NothingToSearch("Every company in your list is checked.")
        return SourcingAsk(task=task, check=companies, known_competitors=_known(view.competitors))
    return SourcingAsk()


def stored(params: Mapping[str, Any] | None) -> SourcingAsk:
    """What the run was asked, without the rules: those are read when it is sent."""
    return SourcingAsk.model_validate((params or {}).get("ask") or {})


def to_params(ask: SourcingAsk) -> dict[str, Any]:
    return {"ask": ask.model_dump(mode="json", exclude={"rules"})}


async def of_run(db: AsyncSession, *, user_id: UUID, run_id: UUID) -> SourcingAsk:
    run = await pipeline_run_db.get_pipeline_run(db, user_id=user_id, run_id=run_id)
    if run is None:
        raise FounderRunNotFound()
    ask = stored(run.params)
    if ask.task not in ("all", "check"):
        # No company is decided, so there is nobody to answer the rules about.
        return ask
    basis = await founder_checks.basis_of_run(db, user_id=user_id, run=run)
    rules = rule_asks.rules_for(basis.checks, types=basis.types, works_with=basis.works_with)
    return ask.model_copy(update={"rules": rules})


NO_NEW_INVESTOR = "This search found no investor you do not already have."


def notes_for(task: SearchTask, own: FounderResultBody, *, new_investors: int) -> list[str]:
    """Why a search for one thing may have added nothing. Sourcing cannot say
    it for investors: it does not know which ones the founder has."""
    if task == "investors" and own.investors and not new_investors:
        return [*own.notes, NO_NEW_INVESTOR]
    return own.notes
