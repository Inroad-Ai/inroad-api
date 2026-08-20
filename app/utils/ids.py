from __future__ import annotations

import hashlib

_SYNTHETIC_ID_CHARS = 16


def synthetic_external_id(domain: str, title: str) -> str:
    """Stable id for a posting from a source that publishes none of its own.

    A careers page is read as scraped markdown, so a role has no identity
    beyond its title. Hashing domain and title reproduces exactly the key
    those postings already had, which means the title is the identity: an
    edited title reads as a new posting. Sources that publish their own ids
    should pass those instead.
    """
    digest = hashlib.sha256(f"{domain}|{title}".encode()).hexdigest()
    return digest[:_SYNTHETIC_ID_CHARS]
