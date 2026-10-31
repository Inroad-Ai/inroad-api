"""The shared result shape every enrichment connector's lookup returns, so
services/connectors/enrichment.py can treat Apollo, Hunter, and whatever
comes next identically."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass
class ContactMatch:
    email: str | None
    linkedin_url: str | None


@dataclass(frozen=True)
class FoundContact:
    """A person a connector found at a domain, not looked up by name."""

    name: str
    title: str | None
    email: str
    linkedin_url: str | None
