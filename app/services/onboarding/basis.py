"""How sure we are of a fact the signup lookup read. Worked out when the row is
read, from where it came from; nothing about it is stored."""

from __future__ import annotations

from app.schemas.onboarding import Basis
from app.services.onboarding.sources import domain_site, github, gravatar, personal_site

# Each of these matches the person to the record by something strict: the email's
# work domain, the account's own public email or commits, the email's hash, or a
# page the lookup reached from their own profile and read with proof on the page.
_STRICT = frozenset(
    {
        domain_site.SOURCE_NAME,
        github.SOURCE_NAME,
        gravatar.SOURCE_NAME,
        personal_site.SOURCE_NAME,
    }
)


def basis_for(*, source: str, source_name: str | None) -> Basis:
    """`told` when the person typed or edited it, `verified` for a connected account,
    `likely` for one strict public source, otherwise `guess`."""
    if source == "told":
        return "told"
    if source == "connected":
        return "verified"
    if source == "public" and source_name in _STRICT:
        return "likely"
    return "guess"
