"""A customer answered the founder: the reply, written from the founder's
product, what was found about the company and what was already sent. Nothing is
saved or sent, and neither text is logged."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError
from app.journeys.founder import service
from app.journeys.founder.reply_schemas import (
    FounderReply,
    FounderReplyIn,
    ReplyBasis,
    ReplyLine,
    ReplyWant,
)
from app.models.outreach_draft import OutreachDraft
from app.models.person import Person
from app.pipelines.founder_customers.db import founder_contacts as contacts_db
from app.pipelines.founder_customers.db import founder_products as products_db
from app.pipelines.founder_customers.schemas.founder import Customer
from app.pipelines.founder_customers.services import writing_style
from app.services import people_records, reply_writer
from app.services.model_call import data_line

MAX_QUOTES = 3
MAX_LINES = 8
MAX_WANTS = 4
MAX_DETAIL = 300
MAX_HEADLINE = 60
MAX_SENT = 1500

_NOT_FOUND = AppError(
    "founder_contact_not_found", "This customer has no message yet.", status_code=404
)
_NO_PRODUCT = AppError(
    "person_context_missing",
    "Fill in your product first, so the reply has facts to use.",
    status_code=409,
)

_SHAPE = """{"headline": "what they want, to follow their first name, e.g. asks for a price",
"wants": [{"ask": "one thing they want", "answer": "the answer from the facts, or null"}],
"greeting": "Hi <first name>,",
"lines": [{"text": "one short paragraph of the reply", "basis": "F1" or null}]}
"basis" is the id of the one fact a line comes from. When no fact answers something they ask,
its "answer" is null and the reply says the user will come back to them on it"""
_NUMBER = re.compile(r"\d+(?:[.,:]\d+)*")
_DAY = re.compile(r"\b(?:mon|tues|wednes|thurs|fri|satur|sun)day\b", re.IGNORECASE)


class _Want(BaseModel):
    ask: str = ""
    answer: str | None = None


class _Line(BaseModel):
    text: str = ""
    basis: str | None = None


class _Drafted(BaseModel):
    headline: str = ""
    wants: list[_Want] = Field(default_factory=list)
    greeting: str = ""
    lines: list[_Line] = Field(default_factory=list)

    def reply(self) -> str:
        body = [line.text.strip() for line in self.lines[:MAX_LINES] if line.text.strip()]
        if not body:
            return ""
        return "\n\n".join(filter(None, [self.greeting.strip(), *body]))


@dataclass(frozen=True)
class _Fact:
    kind: Literal["product", "company", "sent"]
    title: str
    detail: str
    url: str | None = None


def _product_facts(product: dict[str, Any]) -> list[_Fact]:
    site = str(product["website"]) if product.get("website") else None
    rows = [
        ("Your product", f"{product.get('name')}: {product.get('one_liner')}"),
        ("What it does", product.get("description")),
        ("Price", product.get("price")),
        ("Works with", ", ".join(product.get("works_with") or [])),
        ("Features", ", ".join(product.get("features") or [])),
    ]
    return [
        _Fact("product", title, data_line(detail)[:MAX_DETAIL], site)
        for title, detail in rows
        if data_line(detail)
    ]


def _company_facts(customer: Customer) -> list[_Fact]:
    return [
        _Fact("company", f"About {customer.name}", data_line(p.quote)[:MAX_DETAIL], p.url)
        for p in customer.proof[:MAX_QUOTES]
    ]


def _sent_emails(drafts: list[OutreachDraft], person: Person) -> list[str]:
    """What reached them. With none sent from here but marked as contacted, the
    message they were given by hand."""
    emails = [d for d in drafts if d.channel == "email"]
    sent = [d for d in emails if d.sent_at]
    if not sent and person.stage in ("contacted", "replied"):
        sent = emails[-1:]
    return [data_line(d.body)[:MAX_SENT] for d in sent]


def _adds_numbers(known: str):
    """A price, date, time or day the reply has and no fact does."""
    numbers = set(_NUMBER.findall(known))
    days = {day.casefold() for day in _DAY.findall(known)}

    def wrong(text: str) -> bool:
        return bool(
            set(_NUMBER.findall(text)) - numbers
            or {day.casefold() for day in _DAY.findall(text)} - days
        )

    return wrong


async def write_reply(
    db: AsyncSession, *, user_id: UUID, goal_id: UUID, person_id: UUID, body: FounderReplyIn
) -> FounderReply:
    await service._founder_goal(db, user_id=user_id, goal_id=goal_id)
    contact = await contacts_db.get_by_person(
        db, user_id=user_id, goal_id=goal_id, person_id=person_id
    )
    person = await db.get(Person, person_id) if contact else None
    if contact is None or person is None:
        raise _NOT_FOUND
    people_records.ensure_not_paused(person)
    product = await products_db.get_product(
        db, user_id=user_id, goal_id=goal_id, product_id=contact.product_id
    )
    details = ((product.intent if product else None) or {}).get("product")
    if not details:
        raise _NO_PRODUCT
    customer = Customer.model_validate(contact.customer)
    drafts = await contacts_db.drafts_by_person(
        db, user_id=user_id, goal_id=goal_id, person_ids=[person.id]
    )
    sent = _sent_emails(drafts.get(person.id, []), person)
    facts = _product_facts(details) + _company_facts(customer)
    facts += [_Fact("sent", "Your email", text[:MAX_DETAIL]) for text in sent[:1]]
    by_id = {f"F{n}": fact for n, fact in enumerate(facts, start=1)}

    buyer = customer.contact.person
    numbered = "\n".join(f"{key} ({f.title}): {f.detail}" for key, f in by_id.items())
    data = f"""THE PERSON: {data_line(buyer.name) if buyer else "no name known"}
THEIR ROLE: {data_line(person.title) or "-"}
THEIR COMPANY: {data_line(customer.name)}
FACTS:
{numbered}
EMAILS THE USER SENT THEM:
{chr(10).join(sent) or "-"}
THE REPLY SO FAR: {data_line(body.current_reply) or "-"}
WHAT THE USER WANTS THE REPLY TO SAY OR CHANGE: {data_line(body.wish) or "-"}
THEIR MESSAGE: {data_line(body.their_message)}"""
    known = [
        *(f.detail for f in facts),
        *sent,
        body.their_message,
        body.wish or "",
        body.current_reply or "",
        person.name,
        customer.name,
    ]
    adds_numbers = _adds_numbers(" ".join(known))
    rules = await writing_style.load(db, user_id=user_id, goal_id=goal_id)
    drafted, text = await reply_writer.write(
        db,
        user_id=user_id,
        prompt=reply_writer.build_prompt(shape=_SHAPE, data=data, rules=rules),
        schema=_Drafted,
        text_of=_Drafted.reply,
        known=known,
        also_wrong=adds_numbers,
    )

    lines: list[ReplyLine] = []
    for line in drafted.lines[:MAX_LINES]:
        key = (line.basis or "").strip().upper()
        if line.text.strip():
            lines.append(ReplyLine(text=line.text.strip(), basis=key if key in by_id else None))
    wants: list[ReplyWant] = []
    for want in drafted.wants[:MAX_WANTS]:
        ask = data_line(want.ask)[:MAX_DETAIL]
        answer = data_line(want.answer)[:MAX_DETAIL]
        if ask and not adds_numbers(ask):
            wants.append(
                ReplyWant(ask=ask, answer=answer if answer and not adds_numbers(answer) else None)
            )
    headline = data_line(drafted.headline).rstrip(".")[:MAX_HEADLINE]
    used = {line.basis for line in lines}
    return FounderReply(
        text=text,
        headline=headline if headline and not adds_numbers(headline) else None,
        wants=wants,
        greeting=drafted.greeting.strip() or None,
        lines=lines,
        basis=[
            ReplyBasis(id=key, kind=f.kind, title=f.title, detail=f.detail, url=f.url)
            for key, f in by_id.items()
            if key in used
        ],
    )
