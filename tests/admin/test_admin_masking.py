from app.services.admin.masking import mask_email, mask_phone, mask_text


def test_email_masking_keeps_only_the_minimum_identifier() -> None:
    assert mask_email("alice@example.com") == "a***@example.com"
    assert mask_email("invalid") == "***"
    assert mask_email(None) is None


def test_phone_and_generic_text_masking_never_return_the_value() -> None:
    assert mask_phone("+92 300 1234567") == "***4567"
    assert mask_phone("1234") == "***"
    assert mask_text("Alice") == "***"
