"""The two auth emails. Kept out of services/auth.py so the flow logic and
the copy don't have to be read together."""

from __future__ import annotations

from urllib.parse import quote

from app.core.settings import settings
from app.services import email as email_service


def _link(path: str, token: str) -> str:
    return f"{settings.app_url.rstrip('/')}{path}?token={quote(token)}"


async def send_verification_email(*, to: str, token: str) -> None:
    await email_service.send_email(
        to=to,
        subject="Confirm your Introlee email",
        body=(
            "Confirm your email address to finish setting up your Introlee account:\n\n"
            f"{_link('/verify-email', token)}\n\n"
            "The link works for 24 hours. If you didn't sign up, ignore this email.\n"
        ),
    )


async def send_password_reset_email(*, to: str, token: str) -> None:
    await email_service.send_email(
        to=to,
        subject="Reset your Introlee password",
        body=(
            "Someone asked to reset the password on your Introlee account. "
            "Set a new one here:\n\n"
            f"{_link('/reset-password', token)}\n\n"
            "The link works for 1 hour and can only be used once. "
            "If this wasn't you, ignore this email; nothing has changed.\n"
        ),
    )
