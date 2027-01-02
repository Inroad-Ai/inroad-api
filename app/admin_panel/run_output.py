"""What a run was asked for and what it gave back, in one shape for every kind.

Companies and what was read about them are shown in full. A private person is
shown by initials and role only, and an address, a phone number or a message is
never included: those keep their own audited reveal."""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any
from uuid import UUID

from pydantic import ValidationError
from sqlalchemy.ext.asyncio import AsyncSession

from app.admin_panel import db as panel_db
from app.admin_panel.access import mask_name
from app.admin_panel.schemas import (
    RunFact,
    RunOutput,
    RunResultGroup,
    RunResultItem,
    RunResultSource,
)
from app.models.goal import Goal
from app.models.person import Person
from app.models.pipeline_run import PipelineRun
from app.models.pipeline_step import PipelineStep
from app.pipelines.founder_customers.schemas.facts import Funding
from app.pipelines.founder_customers.schemas.founder import Customer, FounderResultBody, Investor
from app.pipelines.founder_customers.schemas.product_read import ProductReadResult, Sourced

MAX_ITEMS = 100
_TEXT = 600
_PUBLIC_ROUTES = frozenset({"contact_form", "join_link"})
_UNREADABLE = "The saved result has an older shape and could not be read."


def _clip(value: Any) -> str:
    text = " ".join(str(value).split())
    return text if len(text) <= _TEXT else text[: _TEXT - 1].rstrip() + "…"


_NAMES = {
    "hn_posts": "Hacker News posts",
    "hn": "Hacker News",
    "yc": "Y Combinator",
    "github": "GitHub",
    "none": "No contact found",
}


def _words(key: str) -> str:
    if key in _NAMES:
        return _NAMES[key]
    text = key.replace("_", " ").strip()
    return text[:1].upper() + text[1:]


def _fact(label: str, value: Any) -> RunFact | None:
    """None when there is nothing to show, so an empty field never looks like an answer."""
    values = value if isinstance(value, list) else [value]
    shown = [_clip(item) for item in values if item not in (None, "", [], {})]
    return RunFact(label=label, values=shown) if shown else None


def _facts(*pairs: tuple[str, Any]) -> list[RunFact]:
    return [fact for label, value in pairs if (fact := _fact(label, value))]


def _dict(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _list(value: Any) -> list[Any]:
    return value if isinstance(value, list) else []


def _initials(name: str | None) -> str:
    first, _, last = (name or "").strip().partition(" ")
    return mask_name(first, last.split(" ")[-1] if last else None) or "Someone"


def _group(key: str, label: str, items: Iterable[RunResultItem]) -> RunResultGroup:
    found = list(items)
    return RunResultGroup(key=key, label=label, total=len(found), items=found[:MAX_ITEMS])


def _removed(counts: dict[str, Any]) -> list[RunFact]:
    return [
        RunFact(label=_words(key), values=[str(value)])
        for key, value in counts.items()
        if isinstance(value, int) and value > 0
    ]


# ---------- input ----------


def run_input(run: PipelineRun, goal: Goal | None) -> list[RunFact]:
    params = _dict(run.params)
    if run.kind == "founder_customers":
        return _founder_input(_dict(params.get("profile")))
    if run.kind == "founder_product_read":
        return _facts(
            ("Website to read", params.get("website")),
            ("Then", "Search for customers" if params.get("then_search") else None),
        )
    if run.kind == "meet_people_find":
        intent = _dict(params.get("intent"))
        return _facts(
            ("Who to meet", intent.get("who")),
            ("Why", intent.get("why")),
            ("Where", _list(intent.get("where"))),
            ("People left out", len(_list(intent.get("leave_out"))) or None),
            ("Search", "Find more people" if params.get("find_more") else None),
        )
    if run.kind == "company_match" and goal:
        intent = _dict(goal.intent)
        return _facts(
            ("Target roles", _list(intent.get("target_roles"))),
            ("Location", intent.get("location")),
            ("Ways of working", _list(intent.get("work_preference"))),
            ("Regions", _list(intent.get("regions"))),
            ("Specialties", _list(intent.get("specialties"))),
        )
    if run.kind == "outreach_draft":
        step = params.get("sequence_index")
        return _facts(
            ("Message", "First message" if not step else f"Follow-up {step}"),
            ("Angle", params.get("angle")),
            ("Held for review", "Yes" if params.get("hold") else None),
        )
    if run.kind == "onboarding_lookup":
        return _facts(("Looked up", "The account's own verified email address"))
    return []


def input_note(run: PipelineRun, goal: Goal | None) -> str | None:
    if run.kind == "company_match" and goal:
        return "From the goal as it is now. It may have changed since this run."
    return None


def _founder_input(profile: dict[str, Any]) -> list[RunFact]:
    product = _dict(profile.get("product"))
    where = _dict(profile.get("where"))
    exclude = _dict(profile.get("exclude"))
    customers = []
    for item in _list(profile.get("customer_types")):
        name, about = _dict(item).get("name"), _dict(item).get("description")
        customers.append(f"{name}: {about}" if about and about != name else name)
    places = _list(where.get("cities")) + _list(where.get("countries"))
    return _facts(
        ("Product", product.get("name")),
        ("Website", product.get("website")),
        ("What it is", product.get("one_liner") or product.get("description")),
        ("Category", product.get("category")),
        ("Customers to find", customers),
        ("Where", places or _words(str(where.get("scope") or ""))),
        (
            "Left out",
            _list(exclude.get("companies")) + [_words(str(k)) for k in _list(exclude.get("kinds"))],
        ),
    )


# ---------- output ----------


async def run_output(db: AsyncSession, run: PipelineRun, steps: list[PipelineStep]) -> RunOutput:
    if run.kind in ("founder_customers", "founder_product_read"):
        stored = await panel_db.founder_result(db, run.id)
        if stored is None:
            return RunOutput()
        read = _founder if run.kind == "founder_customers" else _product
        try:
            return read(stored)
        except ValidationError:
            return RunOutput(notes=[_UNREADABLE])
    if run.kind == "meet_people_find":
        return await _people(db, run)
    if run.kind == "company_match":
        return await _matches(db, run, steps)
    if run.kind == "job_people_find":
        return await _job_people(db, run, steps)
    if run.kind == "outreach_draft":
        return await _drafts(db, run)
    if run.kind == "onboarding_lookup":
        return _lookup(steps)
    return RunOutput()


def _founder(stored: dict[str, Any]) -> RunOutput:
    body = FounderResultBody.model_validate(stored)
    customers = sorted(body.customers, key=lambda customer: customer.rank)
    checked = [customer for customer in customers if customer.checked and not customer.checking]
    unchecked = [customer for customer in customers if not customer.checked or customer.checking]
    groups = [_group("customers", "Customers", map(_customer, checked))]
    if unchecked:
        groups.append(_group("unchecked", "Found, not checked yet", map(_customer, unchecked)))
    groups += [
        _group(
            "competitors",
            "Competitors",
            (
                RunResultItem(title=c.name, url=c.website, summary=_clip(c.about))
                for c in body.competitors
            ),
        ),
        _group("investors", "Investors in those competitors", map(_investor, body.investors)),
    ]
    return RunOutput(
        groups=groups,
        totals=_facts(
            ("Candidates looked at", body.stats.candidates),
            ("Olostep credits", body.stats.olostep_credits),
            ("AI calls", body.stats.llm_calls),
        ),
        removed=_removed(body.stats.removed.model_dump()),
        notes=[_clip(note) for note in body.notes],
    )


def _customer(customer: Customer) -> RunResultItem:
    person = customer.kind == "person"
    contact = customer.contact
    email = contact.email.status if contact.email else None
    funding = customer.funding
    return RunResultItem(
        title=_initials(customer.name) if person else customer.name,
        url=None if person else customer.url,
        summary=_clip(customer.facts.about) if customer.facts and customer.facts.about else None,
        reason=_clip(customer.why) or None,
        facts=_facts(
            ("Customer type", _words(customer.customer_type.replace("-", " "))),
            ("Team size", f"About {customer.staff}" if customer.staff else None),
            ("Funding", funding and _funding(funding)),
            ("How to reach", _words(contact.route)),
            ("Contact page", contact.link if contact.route in _PUBLIC_ROUTES else None),
            ("Contact", contact.person and (contact.person.title or "Named person")),
            ("Email", email and _words(email)),
        ),
        found_by=[f"{_words(found.source)}: {_clip(found.query)}" for found in customer.found_with]
        or [_words(source) for source in customer.found_by],
        sources=[]
        if person
        else [
            RunResultSource(url=proof.url, quote=_clip(proof.quote), date=proof.date)
            for proof in customer.proof
        ],
    )


def _funding(funding: Funding) -> str:
    amount = f"${funding.amount_usd:,}" if funding.amount_usd else None
    return " ".join(filter(None, (funding.stage, amount, f"({funding.reported_on})")))


def _investor(investor: Investor) -> RunResultItem:
    return RunResultItem(
        title=investor.name,
        facts=_facts(
            ("Kind", _words(investor.kind)),
            (
                "Backs",
                [
                    f"{backing.competitor} ({backing.round})"
                    if backing.round
                    else backing.competitor
                    for backing in investor.backs
                ],
            ),
        ),
        sources=[
            RunResultSource(url=backing.url, quote=backing.quote and _clip(backing.quote))
            for backing in investor.backs
        ],
    )


def _product(stored: dict[str, Any]) -> RunOutput:
    read = ProductReadResult.model_validate(stored)
    groups: list[RunResultGroup] = []
    if product := read.product:
        fields: list[RunResultItem] = []
        for name in type(product).model_fields:
            value = getattr(product, name)
            found = [v for v in (value if isinstance(value, list) else [value]) if _is_sourced(v)]
            if found:
                fields.append(
                    RunResultItem(
                        title=_words(name),
                        summary="\n".join(_clip(item.value) for item in found),
                        sources=_sources((item.url, item.quote) for item in found),
                    )
                )
        groups.append(_group("product", "Product facts", fields))
        groups.append(
            _group(
                "segments",
                "Suggested customer types",
                (
                    RunResultItem(
                        title=segment.name,
                        reason=_clip(segment.why) or None,
                        sources=_sources([(segment.url, segment.quote)]),
                    )
                    for segment in product.segments
                ),
            )
        )
    groups.append(
        _group(
            "pages",
            "Pages read",
            (
                RunResultItem(
                    title=page.title or page.url,
                    url=page.url,
                    facts=_facts(("Kind of page", _words(page.page_type))),
                )
                for page in read.pages
            ),
        )
    )
    return RunOutput(groups=groups, notes=[_clip(note) for note in read.notes])


def _is_sourced(value: Any) -> bool:
    return isinstance(value, Sourced)


def _sources(pairs: Iterable[tuple[str | None, str | None]]) -> list[RunResultSource]:
    return [
        RunResultSource(url=url, quote=_clip(quote) if quote else None)
        for url, quote in dict.fromkeys(pairs)
        if url
    ]


def _person(person: Person, domain: str | None = None) -> RunResultItem:
    return RunResultItem(
        title=_initials(person.name),
        summary=person.title,
        reason=_clip(person.why or person.contact_reason or "") or None,
        score=person.fit_score,
        facts=_facts(
            ("Company", person.org_name or person.org_domain or domain),
            ("Location", person.location),
            ("Email", _words(person.email_status) if person.email_status else None),
        ),
        found_by=[_words(source) for source in person.found_by or []]
        or ([_words(person.source)] if person.source else []),
    )


async def _people(db: AsyncSession, run: PipelineRun) -> RunOutput:
    result = await panel_db.meet_result(db, run.id)
    people = await panel_db.people_of_run(db, run.user_id, run.id)
    if result is None and not people:
        return RunOutput()
    counts = _dict(result.counts) if result else {}
    groups = [_group("people", "People", map(_person, people))]
    if missed := _list(result.just_missed) if result else []:
        groups.append(
            _group(
                "just_missed",
                "Nearly made the list",
                (
                    RunResultItem(
                        title=_initials(_dict(_dict(item).get("person")).get("name")),
                        summary=_dict(_dict(item).get("person")).get("title"),
                        reason=_words(str(_dict(item).get("reason") or "")) or None,
                    )
                    for item in missed
                ),
            )
        )
    return RunOutput(
        groups=groups,
        totals=_facts(
            ("Searches made", counts.get("searched")),
            ("Pages read", counts.get("pages_read")),
            ("Candidates looked at", counts.get("candidates")),
            ("Olostep credits", counts.get("olostep_credits")),
            ("AI calls", counts.get("llm_calls")),
        ),
        removed=_removed(_dict(counts.get("removed"))),
        notes=[_clip(note) for note in (_list(result.notes) if result else [])],
    )


async def _matches(db: AsyncSession, run: PipelineRun, steps: list[PipelineStep]) -> RunOutput:
    ids: dict[UUID, None] = {}
    for step in steps:
        for value in _list(_dict(step.output).get("saved_company_ids")):
            ids[UUID(str(value))] = None
    queries = [
        query
        for step in steps
        for query in _list(_dict(step.output).get("search_queries"))
        if isinstance(query, str)
    ]
    rows = await panel_db.companies_by_id(db, run.user_id, list(ids))
    items = [
        RunResultItem(
            title=company.domain,
            url=company.homepage_url or f"https://{company.domain}",
            summary=_clip(company.homepage_description) if company.homepage_description else None,
            reason="; ".join(_clip(reason) for reason in company.fit_reasons or []) or None,
            score=company.fit_score,
            facts=_facts(
                ("Role", company.matched_role_title),
                ("Posted", company.matched_posted_text),
                ("Open roles", company.open_roles),
                ("Checked by", _words(company.verified_via) if company.verified_via else None),
            ),
            found_by=[_words(company.match_source)] if company.match_source else [],
            sources=_sources([(company.matched_role_url, None), (company.careers_url, None)]),
        )
        for company in sorted(rows, key=lambda row: row.fit_score or 0, reverse=True)
    ]
    gone = len(ids) - len(rows)
    return RunOutput(
        groups=[_group("companies", "Companies matched", items)],
        totals=_facts(("Searches written", queries)),
        notes=[f"{gone} matched companies were deleted later."] if gone else [],
    )


async def _job_people(db: AsyncSession, run: PipelineRun, steps: list[PipelineStep]) -> RunOutput:
    final = next((_dict(s.output) for s in reversed(steps) if s.step_name == "ways_in"), None)
    if final is None:
        return RunOutput()
    company_id = _dict(run.params).get("company_id")
    people = (
        await panel_db.people_of_company(db, run.user_id, UUID(company_id)) if company_id else []
    )
    ways = []
    for way in map(_dict, _list(final.get("ways"))):
        value = str(way.get("value") or "")
        web = value.startswith(("http://", "https://"))
        ways.append(RunResultItem(title=str(way.get("label") or "-"), url=value if web else None))
    return RunOutput(
        groups=[
            _group("people", "People at the company now", map(_person, people)),
            _group("ways", "Other ways in", ways),
        ],
        totals=[RunFact(label="New people found", values=[str(final.get("found") or 0)])],
    )


async def _drafts(db: AsyncSession, run: PipelineRun) -> RunOutput:
    params = _dict(run.params)
    if not params.get("person_id"):
        return RunOutput()
    drafts = await panel_db.drafts_of_run(
        db, run, UUID(params["person_id"]), int(params.get("sequence_index") or 0)
    )
    items = [
        RunResultItem(
            title=f"{_words(draft.channel)} draft",
            facts=_facts(
                (
                    "State",
                    "Sent" if draft.sent_at else "Scheduled" if draft.scheduled_for else "Draft",
                ),
                ("Length", f"{len(draft.body.split())} words"),
            ),
        )
        for draft in drafts
    ]
    return RunOutput(
        groups=[_group("drafts", "Messages written", items)],
        notes=["The text is private. Open it from the person's Messages tab."] if items else [],
    )


def _lookup(steps: list[PipelineStep]) -> RunOutput:
    items = []
    for step in steps:
        keys = [_words(str(key)) for key in _list(_dict(step.output).get("keys"))]
        if keys:
            items.append(
                RunResultItem(title=_words(step.step_name), facts=_facts(("Details found", keys)))
            )
    return RunOutput(groups=[_group("sources", "Places that knew something", items)])
