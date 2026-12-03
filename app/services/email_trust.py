"""How far an email address can be trusted, and which of two addresses for
the same person wins. Pure: no I/O, so the ordering is testable on its own."""

from __future__ import annotations

from app.schemas.dossier import EmailStatus

# Most trusted first. A bounced address is below everything: it is known bad.
TRUST_ORDER: tuple[EmailStatus, ...] = (
    EmailStatus.published,
    EmailStatus.verified,
    EmailStatus.accept_all,
    EmailStatus.unverified,
    EmailStatus.guessed,
    EmailStatus.unknown,
    EmailStatus.bounced,
)

# Sources that read the address off the company's own pages.
_PUBLISHED_SOURCES = frozenset({"company-site", "job-posting", "team-page"})


def trust_rank(status: str | None) -> int:
    """Higher is more trusted. An address with no recorded status ranks as unknown."""
    if status is None:
        return trust_rank(EmailStatus.unknown)
    try:
        return len(TRUST_ORDER) - 1 - TRUST_ORDER.index(EmailStatus(status))
    except ValueError:
        return trust_rank(EmailStatus.unknown)


def is_at_least_as_trustworthy(new: str | None, current: str | None) -> bool:
    return trust_rank(new) >= trust_rank(current)


def default_status(email: str | None, source: str | None) -> EmailStatus | None:
    """For an address stored without a status: published when the source read it
    off the company's own page (no provider suffix), otherwise unknown."""
    if not email:
        return None
    if source in _PUBLISHED_SOURCES:
        return EmailStatus.published
    return EmailStatus.unknown
