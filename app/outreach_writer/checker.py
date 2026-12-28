from __future__ import annotations

import re

from app.outreach_evidence.schemas import EvidencePack
from app.outreach_writer.channels import LINKEDIN_MAX_CHARS
from app.outreach_writer.schemas import WriterAnswer

MIN_WORDS = 30
MAX_WORDS = 75
_GREETING_ALLOWANCE = 40
SUBJECT_MAX_CHARS = 60
_COPIED_WORDS = 12
_MIN_SHARED_WORD_CHARS = 5

_WORD = re.compile(r"[^\W_]+")
_JOB_EXTRA = re.compile(r"\s*[(\[|,\u2013\u2014]|\s+[-/]\s+")
_NUMBER = re.compile(r"\d+(?:[.,]\d+)*")
_PLACEHOLDER = re.compile(r"\[[^\]\n]{1,60}\]|\{[^}\n]{1,60}\}|<[A-Za-z][^>\n]{0,60}>")
_WEB_ADDRESS = re.compile(r"https?://|www\.", re.IGNORECASE)
_CLICHE = re.compile(
    r"\b(?:i hope this (?:email |message )?finds you|reaching out|reach out"
    r"|passionate about|excited to|i(?:'ve| have) been following"
    r"|game-chang\w+|synerg\w+|leverag\w+|streamlin\w+|seamless\w*|unlock\w*"
    r"|revolutioni[sz]\w+|i would love to)\b",
    re.IGNORECASE,
)
_UNSEEN_PRAISE = re.compile(
    r"\b(?:caught my eye|impressed|impressive|elegant\w*|beautiful\w*"
    r"|clean(?:ly)? (?:code|structure|design|api|architecture|implementation)"
    r"|polished (?:code|work|design|product)"
    r"|well[- ](?:structured|written|designed)|love how|loved how|liked how)\b",
    re.IGNORECASE,
)
_NUMBER_WORDS = re.compile(
    r"\b(?:(?:twenty|thirty|forty|fifty|sixty|seventy|eighty|ninety)[- ]?\w*|hundreds?"
    r"|thousands?|millions?|billions?)\b",
    re.IGNORECASE,
)
_ASK_FOR_JOB_OR_MONEY = re.compile(
    r"\b(?:hire me|hiring me|give me a job|a referral|invest in (?:me|my)|fund (?:me|my)"
    r"|lend me|loan me|your money)\b",
    re.IGNORECASE,
)


_SELF_CLAIM = re.compile(
    r"\bI(?:'ve| have)?\s+(?:previously |recently |already |also )?(?:build|built|develop(?:ed)?"
    r"|led?|launch(?:ed)?|shipped?|created?|manage[ds]?|improved?|designed?|scaled?|founded?"
    r"|work(?:ed)?|maintain(?:ed)?)\b"
    r"|\bmy (?:experience|background)\b",
    re.IGNORECASE,
)
_OUTCOME = re.compile(
    r"\b(?:led to|resulted in|improv\w+|increas\w+|reduc\w+|boost\w+|doubl\w+|cut)\b"
    r"|\b(?:my|our) (?:last|previous|former) (?:role|job|team|company)\b",
    re.IGNORECASE,
)
_SENTENCE = re.compile(r"(?<=[.?])\s+")
# An opening that quotes the page the fact came from reads as if the sender is
# summarising what they just read. Keep the facts to later sentences.
_POINTS_AT_PAGE = re.compile(
    r"\b(?:your|their)\s+(?:github|repository|repo|profile|page|bio|readme|linkedin|website)\b"
    r"|\b(?:looking at|i saw on|based on|reading|i read)\s+your\b",
    re.IGNORECASE,
)
# A sender introduces themself with a first-person pronoun. A message with none
# of these in its opening is all about the recipient and never says who writes.
_SENDER_PRESENT = re.compile(r"\b(?:I|I'm|I've|I am|I have|my|me|we|our|us)\b", re.IGNORECASE)


def tidy(answer: WriterAnswer) -> WriterAnswer:
    return answer.model_copy(
        update={
            "fact_id": answer.fact_id.strip(),
            "subject": " ".join(answer.subject.split()),
            "message": answer.message.strip(),
        }
    )


def _words(text: str) -> list[str]:
    return _WORD.findall(text.lower())


def _numbers(text: str) -> set[str]:
    return set(_NUMBER.findall(text))


def _copies(message: str, sources: list[str]) -> bool:
    words = _words(message)
    runs = {tuple(words[i : i + _COPIED_WORDS]) for i in range(len(words) - _COPIED_WORDS + 1)}
    for source in sources:
        text = _words(source)
        for i in range(len(text) - _COPIED_WORDS + 1):
            if tuple(text[i : i + _COPIED_WORDS]) in runs:
                return True
    return False


def _job_words(job: str) -> set[str]:
    """The words of a job title that name it: what a board adds in brackets or
    after a dash (a place, a team, a contract type) is left out."""
    name = _JOB_EXTRA.split(job, maxsplit=1)[0]
    return set(_words(name)) or set(_words(job))


def names_job(text: str, job: str) -> bool:
    """At least half of the title's own words: "your backend engineer role"
    names a "Senior Backend Engineer (Remote)"."""
    wanted = _job_words(job)
    return 2 * len(wanted & set(_words(text))) >= len(wanted)


def check(
    answer: WriterAnswer,
    pack: EvidencePack,
    *,
    known: str = "",
    person_name: str = "",
    org: str = "",
    job: str = "",
) -> str | None:
    """The first rule the answer breaks, worded so the model can fix it, or
    None. `known` is everything else the message may rely on (the sender's own
    details and wishes): a number is allowed only if it appears there or in
    the facts. `job` is the open job the message is about, when there is one."""
    facts = {f.id: f for f in pack.facts}
    chosen = facts.get(answer.fact_id)
    if chosen is None or not chosen.quotable:
        return "fact_id must be the id of one of the listed facts you may use"
    message = answer.message
    count = len(_words(message))
    if not MIN_WORDS <= count <= MAX_WORDS:
        return f"the message is {count} words; it must be {MIN_WORDS} to {MAX_WORDS}"
    if len(message) + _GREETING_ALLOWANCE > LINKEDIN_MAX_CHARS:
        return "the message is too long for a LinkedIn note"
    if not answer.subject or len(answer.subject) > SUBJECT_MAX_CHARS:
        return f"the subject must be there and under {SUBJECT_MAX_CHARS} characters"
    subject_words = set(_words(answer.subject))
    name_words = {w for w in _words(person_name) if len(w) >= _MIN_SHARED_WORD_CHARS}
    if person_name and subject_words and subject_words.issubset(name_words):
        return "the subject must name the topic you share, not the recipient's name alone"
    if org and subject_words and subject_words == {w for w in _words(org)}:
        return "the subject must name the topic you share, not the recipient's company alone"
    for text in (message, answer.subject):
        if "!" in text:
            return "no exclamation points"
        if "\u2014" in text or "\u2013" in text:
            return "no dashes; use a comma or a full stop"
        if _PLACEHOLDER.search(text):
            return "no placeholders in brackets"
        if _WEB_ADDRESS.search(text):
            return "no web addresses"
    if _CLICHE.search(message):
        return "it uses a stock phrase; say it the way one person would to another"
    if _ASK_FOR_JOB_OR_MONEY.search(message):
        return "never ask for a job, a referral or money"
    if _UNSEEN_PRAISE.search(message):
        return "it praises or describes something the facts do not show; state only what they say"
    if _NUMBER_WORDS.search(message) and not _NUMBER_WORDS.search(
        " ".join(f.text for f in pack.facts) + " " + known
    ):
        return "it states a number in words that is not in the facts"
    allowed = _numbers(known) | {n for f in pack.facts for n in _numbers(f.text)}
    invented = _numbers(message) - allowed
    if invented:
        return f"it states {sorted(invented)[0]}, which is not in the facts"
    if job and not names_job(message, job):
        return f"it does not say which job it is about; name the job: {job}"
    sender_words = {w for w in _words(known) if len(w) >= _MIN_SHARED_WORD_CHARS}
    sentences = _SENTENCE.split(message)
    first_sentence = sentences[0] if sentences else ""
    if _POINTS_AT_PAGE.search(first_sentence):
        return "do not open with the page the fact came from; say the fact in your own words"
    if sentences and not _SENDER_PRESENT.search(" ".join(sentences[:2])):
        return "the opening must say who the sender is, with I, I'm, I've, my or we"
    for sentence in sentences:
        if not _SELF_CLAIM.search(sentence):
            continue
        if not sender_words & set(_words(sentence)):
            return "it claims past work the sender details do not show; leave it out"
        results = {m.group(0).lower() for m in _OUTCOME.finditer(sentence)}
        if any(result not in known.lower() for result in results):
            return "it adds a result or a past role the sender details do not give; leave it out"
    visible = [f.text for f in pack.facts if f.quotable]
    if _copies(message, visible):
        return "it pastes the page's words; put the fact in your own words"
    shared = {w for w in _words(chosen.text) if len(w) >= _MIN_SHARED_WORD_CHARS}
    if not shared & set(_words(message)):
        return "the message does not use the fact you chose in fact_id"
    return None


def retry_note(reason: str) -> str:
    return f"\n\nYour last answer was rejected: {reason}. Write it again and fix that."
