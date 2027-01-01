"""The fit rating and the founder's checks for each found customer. Rules only,
over what the search already returned. Pure: no database here.

A check answers "unknown" when the pages we read do not say: not finding a
word is never taken as proof that it is not true. The search's model may have
answered it from the same pages, and then its quote decides."""

from __future__ import annotations

import re
from collections.abc import Sequence
from datetime import date, timedelta

from app.pipelines.founder_customers.schemas.fit import CheckResult, Fit, FounderCheck
from app.pipelines.founder_customers.schemas.founder import Customer, CustomerType, RuleAnswer
from app.pipelines.founder_customers.services.rule_asks import RECENT_DAYS, answer_to

# How a passed check's reason starts when it says why this company, best first:
# a buying signal, the founder's own words, a tool they work with.
SHOWS, SAYS, NAMES = "Shows: ", "Says ", "Names "
STRONG = 70
GOOD = 45
# A failed check this important or more drops the rating one step. Whether we
# can write to them says nothing about buying, so a contact check does that
# only when the founder made it a must.
IMPORTANT = 3
VERY_IMPORTANT = 4
CONTACT_KINDS = ("person", "reachable")

_PAGE_ROUTES = ("contact_form", "join_link", "profile")
_STOP_WORDS = {"and", "are", "for", "from", "has", "have", "the", "their", "they", "with", "new"}


def default_checks(works_with: Sequence[str]) -> list[FounderCheck]:
    """What the founder starts with, until they save their own."""
    checks = [
        FounderCheck(id="signals", label="Shows a buying signal", kind="signals"),
        FounderCheck(id="recent", label="Said it in the last six months", kind="recent"),
        FounderCheck(id="person", label="Has a named person", kind="person"),
        FounderCheck(id="reachable", label="Has a way to reach them", kind="reachable"),
    ]
    if works_with:
        checks.insert(2, FounderCheck(id="tools", label="Uses a tool you work with", kind="tools"))
    return checks


def _texts(customer: Customer) -> list[str]:
    return [text for text in [customer.why, *(p.quote for p in customer.proof)] if text]


def _has_word(text: str, word: str) -> bool:
    return re.search(rf"(?<!\w){re.escape(word)}(?!\w)", text, re.IGNORECASE) is not None


def _first_match(customer: Customer, words: Sequence[str]) -> tuple[str, str] | None:
    for text in _texts(customer):
        for word in words:
            if _has_word(text, word):
                return word, text
    return None


def _clip(text: str) -> str:
    text = " ".join(text.split())
    return text if len(text) <= 140 else f"{text[:137].rstrip()}..."


def _signal_shown(customer: Customer, types: Sequence[CustomerType]) -> str | None:
    """The first of its type's signals whose every main word is in what was read."""
    kind = next((t for t in types if t.id == customer.customer_type), None)
    if kind is None:
        return None
    text = " ".join(_texts(customer))
    for signal in kind.signals:
        words = [
            w for w in re.findall(r"\w+", signal.casefold()) if len(w) > 2 and w not in _STOP_WORDS
        ]
        if words and all(_has_word(text, word) for word in words):
            return signal
    return None


def _dates(customer: Customer) -> list[date]:
    found = []
    for proof in customer.proof:
        try:
            found.append(date.fromisoformat((proof.date or "")[:10]))
        except ValueError:
            continue
    return found


def _is_recent(customer: Customer, today: date) -> bool | None:
    """None: no sentence has a date."""
    dates = _dates(customer)
    if not dates:
        return None
    return max(dates) >= today - timedelta(days=RECENT_DAYS)


def _route(customer: Customer) -> str | None:
    """verified, page, phone or unchecked: the best way in."""
    contact = customer.contact
    email = contact.email
    if email and email.value and email.status == "verified":
        return "verified"
    if contact.route in _PAGE_ROUTES and contact.link:
        return "page"
    if customer.phone:
        return "phone"
    if email and email.value:
        return "unchecked"
    return None


def _by_words(
    check: FounderCheck,
    customer: Customer,
    *,
    types: Sequence[CustomerType],
    works_with: Sequence[str],
    today: date,
) -> CheckResult:
    def answer(result: str, reason: str) -> CheckResult:
        return CheckResult(id=check.id, label=check.label, result=result, reason=reason)

    if check.kind == "signals":
        signal = _signal_shown(customer, types)
        if signal:
            return answer("pass", f"{SHOWS}{signal}")
        return answer("unknown", "Your signals are not in the words we read")
    if check.kind == "recent":
        recent = _is_recent(customer, today)
        if recent is None:
            return answer("unknown", "The pages we read have no date")
        newest = max(_dates(customer)).isoformat()
        return answer("pass" if recent else "fail", f"Newest date we read: {newest}")
    if check.kind == "tools":
        if not works_with:
            return answer("unknown", "You have not said which tools you work with")
        match = _first_match(customer, works_with)
        if match:
            return answer("pass", f"{NAMES}{match[0]}: {_clip(match[1])}")
        return answer("unknown", "No tool of yours is named in the words we read")
    if check.kind == "person":
        person = customer.contact.person
        if person:
            return answer("pass", f"{person.name}, {person.title}" if person.title else person.name)
        return answer("fail", "Nobody found yet")
    if check.kind == "reachable":
        route = _route(customer)
        if route == "verified":
            return answer("pass", "Email checked")
        if route == "page":
            return answer("pass", "They have a page to reach them")
        if route == "phone":
            return answer("pass", "They list a phone number")
        if route == "unchecked":
            return answer("unknown", "We have an email nobody has checked")
        return answer("fail", "No way in yet")
    match = _first_match(customer, check.words)
    if match is None:
        return answer("unknown", "Not in the words we read")
    result = "pass" if check.kind == "mentions" else "fail"
    return answer(result, f"{SAYS}{match[0]}: {_clip(match[1])}")


def _by_answer(check: FounderCheck, given: RuleAnswer) -> CheckResult:
    """The model's answer, in the words it was read from."""
    holds = (given.answer == "yes") != (check.kind == "avoid")
    words = _clip(given.quote)
    if check.kind == "signals" and holds:
        reason = f"{SHOWS}{words}"
    elif check.kind == "recent" and given.date:
        reason = f"{given.date}: {words}"
    else:
        reason = f"{SAYS}{words}"
    return CheckResult(
        id=check.id,
        label=check.label,
        result="pass" if holds else "fail",
        reason=reason,
        url=given.url,
    )


def evaluate(
    check: FounderCheck,
    customer: Customer,
    *,
    types: Sequence[CustomerType],
    works_with: Sequence[str],
    today: date,
) -> CheckResult:
    result = _by_words(check, customer, types=types, works_with=works_with, today=today)
    if result.result != "unknown":
        return result
    given = answer_to(check, customer, types=types, works_with=works_with)
    return result if given is None else _by_answer(check, given)


def main_reason(checks: Sequence[CheckResult]) -> str | None:
    """Why this company, in the founder's words: the buying signal it shows,
    else the label of their own check it passed, else the tool check's."""
    for start in (SHOWS, SAYS, NAMES):
        for check in checks:
            # A person's name is a reason too, and could start with any of these.
            if check.id == "person" or check.result != "pass":
                continue
            if check.reason.startswith(start):
                return check.reason.removeprefix(SHOWS) if start == SHOWS else check.label
    return None


def rate(
    customer: Customer,
    results: Sequence[CheckResult],
    checks: Sequence[FounderCheck],
    *,
    types: Sequence[CustomerType],
    today: date,
) -> Fit:
    """Points for what they said. A contact gives none. Strong and good need a
    sign they would buy: one of the founder's signals or own words."""
    score = 0
    reasons: list[str] = []

    def add(points: int, reason: str) -> None:
        nonlocal score
        score += points
        reasons.append(reason)

    weights = {check.id: check for check in checks}
    passed = {weights[r.id].kind: r for r in results if r.result == "pass"}
    signal = _signal_shown(customer, types)
    if signal is None and "signals" in passed:
        signal = passed["signals"].reason.removeprefix(SHOWS)
    if signal:
        add(30, f"Shows your signal: {signal}")
    if len(customer.proof) >= 2:
        add(30, f"{len(customer.proof)} sentences from their own pages or posts")
    elif customer.proof:
        add(20, "One sentence from their own pages or posts")
    else:
        reasons.append("No exact words were found")
    recent = _is_recent(customer, today) or "recent" in passed
    if recent:
        add(20, "Said in the last six months")
    if "tools" in passed:
        add(10, "Uses a tool you work with")
    if len(set(customer.found_by)) >= 2:
        add(5, "Found in more than one place")

    missed: list[str] = []
    for result in results:
        check = weights[result.id]
        if check.kind == "mentions" and result.result == "pass":
            add(3 * check.importance, f"Passes your check: {check.label}")
        needed = VERY_IMPORTANT if check.kind in CONTACT_KINDS else IMPORTANT
        if result.result == "fail" and check.importance >= needed:
            missed.append(check.label)

    score = min(score, 100)
    would_buy = signal is not None or "mentions" in passed
    if would_buy:
        rating = "strong" if score >= STRONG else "good" if score >= GOOD else "partial"
    elif recent or "tools" in passed:
        rating = "partial"
    else:
        rating = "unclear"
        reasons.append("Nothing we read shows they need this")
    if missed:
        rating = {"strong": "good", "good": "partial"}.get(rating, rating)
        reasons.append(f"Fails your check: {', '.join(missed)}")
    return Fit(rating=rating, score=score, reasons=reasons)


def annotate(
    customers: Sequence[Customer],
    checks: Sequence[FounderCheck],
    *,
    types: Sequence[CustomerType],
    works_with: Sequence[str],
    today: date,
) -> list[Customer]:
    out = []
    for customer in customers:
        results = [
            evaluate(check, customer, types=types, works_with=works_with, today=today)
            for check in checks
        ]
        fit = rate(customer, results, checks, types=types, today=today)
        out.append(customer.model_copy(update={"fit": fit, "checks": results}))
    return out
