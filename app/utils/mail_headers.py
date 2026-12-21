"""What one message in a thread we started is, told from its headers alone.
Pure. Bodies are never read: the Gmail permission does not allow it."""

from __future__ import annotations

from email.utils import parseaddr
from typing import Literal

Kind = Literal["own", "reply", "auto", "bounce", "delayed"]

# Headers to ask Gmail for, in the order they are used below.
WANTED = (
    "From",
    "Subject",
    "Auto-Submitted",
    "Precedence",
    "X-Autoreply",
    "X-Autorespond",
    "X-Failed-Recipients",
)
_MAIL_SERVERS = frozenset({"mailer-daemon", "postmaster"})
_AUTO_PRECEDENCE = frozenset({"auto_reply", "auto-reply"})


def classify(headers: dict[str, str], *, own_address: str) -> Kind:
    """`headers` is keyed by lower-case name. A delivery notice that says the
    mail is only delayed is not a bounce: Gmail is still trying."""
    sender = headers.get("from", "")
    own = own_address.strip().lower()
    if not sender or own in sender.lower():
        return "own"
    local = parseaddr(sender)[1].lower().partition("@")[0]
    if local in _MAIL_SERVERS or "x-failed-recipients" in headers:
        return "delayed" if "delay" in headers.get("subject", "").lower() else "bounce"
    if (
        headers.get("auto-submitted", "no").strip().lower() != "no"
        or headers.get("precedence", "").strip().lower() in _AUTO_PRECEDENCE
        or "x-autoreply" in headers
        or "x-autorespond" in headers
    ):
        return "auto"
    return "reply"


def bounced_for(headers: dict[str, str], recipient: str | None) -> bool:
    """False when the notice names the failed addresses and ours is not one:
    an older notice about an address that has since been corrected."""
    failed = headers.get("x-failed-recipients", "").lower()
    return not failed or not recipient or recipient.strip().lower() in failed
