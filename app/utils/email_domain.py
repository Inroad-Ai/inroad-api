"""Whether an email address belongs to an organization's own domain."""

from __future__ import annotations

from app.utils.domain import normalize_domain

# Anyone can hold an address here, so it says nothing about where a person works.
FREE_MAIL_DOMAINS = frozenset(
    {
        "gmail.com",
        "googlemail.com",
        "outlook.com",
        "hotmail.com",
        "live.com",
        "msn.com",
        "yahoo.com",
        "ymail.com",
        "icloud.com",
        "me.com",
        "mac.com",
        "aol.com",
        "proton.me",
        "protonmail.com",
        "pm.me",
        "gmx.com",
        "gmx.net",
        "zoho.com",
        "fastmail.com",
        "hey.com",
        "mail.com",
        "yandex.com",
        "qq.com",
        "163.com",
        "users.noreply.github.com",
    }
)
# Second-level labels that sit under a country code: acme.co.uk, acme.com.pk.
_SECOND_LEVEL = frozenset({"co", "com", "org", "net", "gov", "edu", "ac", "or", "ne", "go"})


def _registrable(domain: str) -> str:
    labels = domain.split(".")
    if len(labels) >= 3 and len(labels[-1]) == 2 and labels[-2] in _SECOND_LEVEL:
        return ".".join(labels[-3:])
    return ".".join(labels[-2:])


def email_matches_domain(email: str, domain: str | None) -> bool:
    """True when the address is at the organization's domain or one of its
    subdomains. Free-mail addresses never match."""
    if not domain or "@" not in email:
        return False
    mail_domain = normalize_domain(email.rsplit("@", 1)[1])
    org_domain = normalize_domain(domain)
    if not mail_domain or not org_domain or "." not in org_domain:
        return False
    if mail_domain in FREE_MAIL_DOMAINS or org_domain in FREE_MAIL_DOMAINS:
        return False
    return _registrable(mail_domain) == _registrable(org_domain)
