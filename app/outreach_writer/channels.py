from __future__ import annotations

LINKEDIN_MAX_CHARS = 600


def email_body(*, first_name: str, sender_name: str, message: str) -> str:
    sign_off = f"Regards,\n{sender_name}" if sender_name else "Regards,"
    return f"Hi {first_name},\n\n{message}\n\n{sign_off}"


def linkedin_message(*, first_name: str, message: str) -> str:
    return f"Hi {first_name}, {message}"
