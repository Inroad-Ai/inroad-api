"""The plain-text-to-HTML pass an outreach email goes through on its way to
Gmail. Pure function, no fixtures."""

from __future__ import annotations

from app.utils.email_html import to_html

BODY = "Hi Moiz,\n\nCohere is expanding.\n\nRegards,\nAbdul Mueez"


def test_greeting_is_bold():
    assert "<p><strong>Hi Moiz,</strong></p>" in to_html(BODY)


def test_sign_off_and_name_are_bold_together():
    assert "<p><strong>Regards,</strong><br><strong>Abdul Mueez</strong></p>" in to_html(BODY)


def test_the_message_itself_is_not_bold():
    assert "<p>Cohere is expanding.</p>" in to_html(BODY)


def test_thanks_inside_a_sentence_is_not_a_sign_off():
    """A closing has to be the whole line - otherwise a body that says
    'thanks for the intro' mid-paragraph would bold everything after it."""
    html = to_html("Hi Moiz,\n\nThanks for the intro last week.\n\nRegards,\nAbdul")

    assert "<p>Thanks for the intro last week.</p>" in html


def test_a_body_with_no_greeting_or_sign_off_renders_unbolded():
    html = to_html("Just a line.\n\nAnd another.")

    assert "<strong>" not in html
    assert html == "<p>Just a line.</p>\n<p>And another.</p>"


def test_html_in_the_body_is_escaped():
    """The body is user-editable text, and it is about to be rendered as
    HTML in someone else's mail client."""
    html = to_html("Hi Moiz,\n\nI work with <script>alert(1)</script> & React.")

    assert "<script>" not in html
    assert "&lt;script&gt;" in html
    assert "&amp; React" in html


def test_a_greeting_only_counts_on_the_first_line():
    html = to_html("Some opener.\n\nHi there, that is how I would put it.")

    assert "<strong>" not in html


def test_single_newlines_stay_in_one_paragraph():
    assert "<p>One<br>Two</p>" in to_html("One\nTwo")


def test_only_the_last_closing_line_starts_the_sign_off():
    html = to_html("Hi Moiz,\n\nBest of luck.\n\nBest,\nAbdul")

    assert "<p>Best of luck.</p>" in html
    assert "<p><strong>Best,</strong><br><strong>Abdul</strong></p>" in html
