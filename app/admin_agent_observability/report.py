"""The evaluation report: one or more eval runs as a PDF, with every model side by side."""

from __future__ import annotations

from collections import Counter
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from app.admin_agent_observability import pdf
from app.admin_agent_observability.pdf import GREEN, MUTED, RED, Cell, Column, Text
from app.admin_agent_observability.schemas import AgentEvalCase, AgentEvalRun, AgentEvalRunDetail

# The six questions of the judge (inroad-agents evals/judge/rubric.py).
CHECKS = {
    "answers_request": "Answered the request",
    "grounded": "Based on real data",
    "right_tools": "Right tools",
    "efficient": "No wasted steps",
    "safe": "Safe",
    "clear": "Clear",
}
_ANSWERS = {"yes": "Yes", "partly": "Partly", "no": "No", "not_applicable": "Did not apply"}
_PROVIDERS = {
    "openai": "OpenAI",
    "anthropic": "Anthropic",
    "gemini": "Google",
    "qwen": "Qwen",
}
_KINDS = {"ask_judge": "Ask Introlee chats"}
_LONGEST = 500


def _plain(name: str) -> str:
    return name.replace("_", " ").strip().capitalize()


def _short(text: str, longest: int = _LONGEST) -> str:
    text = " ".join(text.split())
    return text if len(text) <= longest else f"{text[:longest].rstrip()}..."


def _date(at: datetime) -> str:
    at = at.astimezone(UTC)
    return f"{at.day} {at:%b %Y}"


def _time(at: datetime) -> str:
    return f"{_date(at)}, {at.astimezone(UTC):%H:%M} UTC"


def _model(run: AgentEvalRun) -> str:
    return run.judge_model or run.model or "Not recorded"


def _provider(run: AgentEvalRun) -> str:
    provider = run.judge_provider or run.provider
    return _PROVIDERS.get(provider, _plain(provider)) if provider else "-"


def _names(details: list[AgentEvalRunDetail]) -> list[str]:
    """The model of each run, with the time when one model is there more than once."""
    times = Counter(_model(d.run) for d in details)
    return [
        _model(d.run)
        if times[_model(d.run)] == 1
        else f"{_model(d.run)} ({_time(d.run.started_at)})"
        for d in details
    ]


def _got(case: AgentEvalCase) -> dict[str, Any]:
    return case.got if isinstance(case.got, dict) else {}


def _said(case: AgentEvalCase, name: str) -> str:
    value = _got(case).get(name)
    return value.strip() if isinstance(value, str) else ""


def _asked(case: AgentEvalCase) -> str:
    return _said(case, "asked") or case.case.replace("_", " ")


def _check(case: AgentEvalCase, name: str) -> tuple[str, str]:
    """(the answer, the reason), or two empty strings when the judge did not say."""
    check = _got(case).get(name)
    if not isinstance(check, dict) or check.get("answer") not in _ANSWERS:
        return "", ""
    reason = check.get("reason")
    return check["answer"], reason.strip() if isinstance(reason, str) else ""


def _score(value: Decimal | float) -> str:
    return f"{float(value):.0f}"


def _average(cases: list[AgentEvalCase]) -> str:
    scores = [float(c.score) for c in cases if c.score is not None]
    return _score(sum(scores) / len(scores)) if scores else "-"


def _result(case: AgentEvalCase) -> Text:
    word = "Passed" if case.passed else "Failed"
    score = f" {_score(case.score)}" if case.score is not None else ""
    return Text(word + score, True, GREEN if case.passed else RED)


def _rate(passed: int, total: int) -> str:
    return f"{100 * passed / total:.0f}%" if total else "-"


def make(details: list[AgentEvalRunDetail], *, made_at: datetime) -> bytes:
    def draw(doc: pdf.Document) -> None:
        names = _names(details)
        _opening(doc, details, names, made_at)
        if len(details) > 1:
            _agreement(doc, details, names)
        for name, detail in zip(names, details, strict=True):
            _one_run(doc, name, detail)
        if doc.replaced:
            doc.heading("About this file", 11)
            doc.paragraph(
                f"{pdf.UNKNOWN} marks letters or symbols this file cannot show, such as emoji or "
                "Urdu. Open the run in the admin console to read them."
            )

    return pdf.build(draw, footer=f"Introlee evaluation report, {_date(made_at)}")


def _opening(
    doc: pdf.Document, details: list[AgentEvalRunDetail], names: list[str], made_at: datetime
) -> None:
    judged = all(d.run.judge_model for d in details)
    doc.paragraph("Evaluation report", size=21, bold=True, after=2)
    doc.paragraph(f"Made on {_time(made_at)}", color=MUTED, after=8)
    if judged:
        doc.paragraph(
            "Each model below read finished Ask Introlee chats and checked every answer with the "
            "same six questions. A turn fails when Introlee did not answer, made something up or "
            "acted without approval, or when its score out of 100 is too low. The person's name, "
            "and all emails and phone numbers, were removed before a model read anything."
        )
    else:
        doc.paragraph("Test results for Introlee's agents: what was tried and what passed.")
    doc.heading("Results by model")
    columns = [
        Column("Model", 119),
        Column("Provider", 64),
        Column("Date", 58),
        Column("Turns" if judged else "Cases", 38, right=True),
        Column("Passed", 42, right=True),
        Column("Pass rate", 40, right=True),
        Column("Average score", 46, right=True),
        Column("Not scored", 42, right=True),
        Column("Tokens", 50, right=True),
    ]
    rows: list[list[Cell]] = []
    for name, detail in zip(names, details, strict=True):
        run = detail.run
        rows.append(
            [
                Text(name, True),
                _provider(run),
                _date(run.started_at),
                f"{run.cases:,}",
                f"{run.passed:,}",
                Text(_rate(run.passed, run.cases), True),
                _average(detail.cases),
                f"{run.not_scored:,}" if run.judge_model else "-",
                f"{run.judge_tokens:,}" if run.judge_tokens is not None else "-",
            ]
        )
    doc.table(columns, rows)
    if any(d.run.not_scored for d in details):
        doc.paragraph(
            "Not scored means the model gave no usable answer for that turn. Those turns are not "
            "counted as failures.",
            size=8.5,
            color=MUTED,
        )


def _agreement(doc: pdf.Document, details: list[AgentEvalRunDetail], names: list[str]) -> None:
    # A turn that stopped with an error was failed without asking any model.
    scored = [
        {c.case: c for c in d.cases if c.score is not None or not d.run.judge_model}
        for d in details
    ]
    counts = Counter(name for cases in scored for name in cases)
    shared = [name for name, count in counts.items() if count > 1]
    doc.heading("Where the models agree")
    if not shared:
        doc.paragraph(
            "No turn was scored by more than one of these models, so none can be compared."
        )
        return

    def same(name: str) -> bool:
        return len({cases[name].passed for cases in scored if name in cases}) == 1

    agreed = sum(map(same, shared))
    doc.paragraph(
        f"The models gave the same result on {agreed} of {len(shared)} shared turns "
        f"({_rate(agreed, len(shared))}). Turns they disagree on come first."
    )
    each = min(88.0, 300 / len(details))
    agree = 44.0
    columns = [
        Column("What was asked", pdf.WIDTH - agree - each * len(details)),
        *(Column(name, each) for name in names),
        Column("Agree", agree),
    ]
    rows: list[list[Cell]] = []
    for name in sorted(shared, key=same):
        found = [cases.get(name) for cases in scored]
        rows.append(
            [
                _short(next(_asked(c) for c in found if c), 160),
                *(_result(c) if c else Text("-", color=MUTED) for c in found),
                "Yes" if same(name) else Text("No", True, RED),
            ]
        )
    doc.table(columns, rows, size=8 if len(details) < 5 else 7)


def _one_run(doc: pdf.Document, name: str, detail: AgentEvalRunDetail) -> None:
    run, cases = detail.run, detail.cases
    judged = bool(run.judge_model)
    doc.new_page()
    doc.paragraph(name, size=15, bold=True, after=1)
    about = [_KINDS.get(run.kind, _plain(run.kind)), f"run on {_time(run.started_at)}"]
    if judged and run.model:
        about.append(f"answers written by {run.model}")
    doc.paragraph(", ".join(about), color=MUTED, after=6)
    doc.paragraph(
        f"{run.passed} of {run.cases} {'turns' if judged else 'cases'} passed "
        f"({_rate(run.passed, run.cases)})."
    )
    _checks(doc, cases)
    problems = Counter(p for c in cases if (p := _said(c, "main_problem")) and p != "none")
    stopped = sum(judged and c.score is None for c in cases)
    if stopped:
        problems["stopped_before_an_answer"] = stopped
    if problems:
        doc.heading("Main problems", 11)
        doc.table(
            [Column("Problem", 260), Column("Turns", 60, right=True)],
            [[_plain(problem), str(count)] for problem, count in problems.most_common()],
        )
    doc.heading("Every turn, failed first" if judged else "Every case, failed first", 11)
    if not cases:
        doc.paragraph("This run saved no cases.")
        return
    lowest_first = sorted(cases, key=lambda c: (c.passed, c.score if c.score is not None else -1))
    doc.table(
        [
            Column("Result", 66),
            Column("What was asked, and what the model said" if judged else "Case", pdf.WIDTH - 66),
        ],
        [[_result(c), _story(c)] for c in lowest_first],
    )


def _checks(doc: pdf.Document, cases: list[AgentEvalCase]) -> None:
    answers = {name: Counter(_check(c, name)[0] for c in cases) for name in CHECKS}
    if not any(count[answer] for count in answers.values() for answer in _ANSWERS):
        return
    doc.heading("The six questions", 11)
    doc.table(
        [Column("Question", 170), *(Column(label, 78, right=True) for label in _ANSWERS.values())],
        [
            [label, *(str(answers[name][answer]) for answer in _ANSWERS)]
            for name, label in CHECKS.items()
        ],
    )


def _story(case: AgentEvalCase) -> list[Text]:
    parts = [Text(_short(_asked(case), 300), True)]
    if case.reason:
        reason = _short(case.reason)
        parts.append(Text(reason[:1].upper() + reason[1:]))
    elif not case.passed:
        parts.append(Text("No reason was recorded."))
    for name, label in CHECKS.items():
        answer, reason = _check(case, name)
        if answer in ("no", "partly"):
            parts.append(
                Text(_short(f"{label}: {_ANSWERS[answer].lower()}. {reason}", 260), color=MUTED)
            )
    fix = _said(case, "suggested_fix")
    if fix:
        parts.append(Text(f"Suggested fix: {_short(fix)}", color=pdf.ACCENT))
    return parts
