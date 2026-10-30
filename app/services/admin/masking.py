"""Pure masking functions for administrator read views.

The admin API returns masked values by default.  Keeping these helpers pure
makes their behaviour easy to test and prevents a future route from having to
invent its own masking rules.
"""

from __future__ import annotations


def mask_email(value: str | None) -> str | None:
    if value is None:
        return None
    local, separator, domain = value.partition("@")
    if not separator:
        return "***"
    visible = local[:1] if local else ""
    return f"{visible}***@{domain}"


def mask_phone(value: str | None) -> str | None:
    if value is None:
        return None
    digits = "".join(character for character in value if character.isdigit())
    if not digits:
        return "***"
    return f"***{digits[-4:]}" if len(digits) > 4 else "***"


def mask_text(value: str | None) -> str | None:
    if value is None:
        return None
    return "***"
