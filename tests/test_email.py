import smtplib

import pytest

import config
from digest import mailer
from digest.email_html import render_html, render_text, safe_url, subject_line
from digest.models import Digest
from tests.conftest import make_article

pytestmark = pytest.mark.unit


def _digest(**overrides) -> Digest:
    fields = dict(
        date_label="Tuesday, 29 September 2026",
        file_date="2026-09-29",
        overview=("Open models had a big day.", "Regulators moved."),
        top_stories=(make_article(1, category="Models", importance=9, summary="A lab shipped a model."),
                     make_article(2, category="Policy", importance=7, summary="A new rule passed.")),
        also_worth_knowing=(make_article(3, category="Tools"), make_article(4, category="Business")),
        article_count=40,
        source_names=("OpenAI", "The Verge AI"),
        mode="Groq (openai/gpt-oss-120b)",
        notes=("Unavailable today: Wired AI.",),
    )
    fields.update(overrides)
    return Digest(**fields)


def _settings(**overrides) -> mailer.EmailSettings:
    fields = dict(sender="digest@gmail.com", app_password="abcdabcdabcdabcd", sender_name="AI News Digest",
                  recipients=("me@example.com", "me2@example.org"))
    fields.update(overrides)
    return mailer.EmailSettings(**fields)


# --- HTML newsletter -----------------------------------------------------------

def test_newsletter_contains_every_section_and_story():
    html = render_html(_digest())
    for text in ("TODAY IN AI", "TOP STORIES", "ALSO WORTH KNOWING", "Open models had a big day.",
                 "AI story number 1", "A lab shipped a model.", "importance 9/10", "Unavailable today: Wired AI."):
        assert text in html
    assert 'href="https://example.com/story-1"' in html


def test_scraped_text_is_escaped_and_bad_links_are_blocked():
    evil = make_article(1, title='<script>alert("x")</script>', url="javascript:alert(1)",
                        category="Models", importance=5, summary="<img src=x onerror=boom>")
    html = render_html(_digest(top_stories=(evil,)))
    assert "<script>" not in html and "<img" not in html
    assert "&lt;script&gt;" in html
    assert "javascript:" not in html
    assert safe_url("data:text/html,hi") == "#"


def test_pdf_link_only_when_available():
    assert "Download today" not in render_html(_digest())
    html = render_html(_digest(), pdf_url="https://github.com/me/repo/blob/main/reports/x.pdf")
    assert "Download today" in html and "reports/x.pdf" in html


def test_plain_text_version_has_links():
    text = render_text(_digest(), pdf_url="https://github.com/x.pdf")
    assert "1. AI story number 1" in text
    assert "https://example.com/story-1" in text
    assert "PDF: https://github.com/x.pdf" in text
    assert "ALSO WORTH KNOWING" in text
    assert "ALSO WORTH KNOWING" not in render_text(_digest(also_worth_knowing=()))


def test_subject_line_uses_lead_story_and_stays_short():
    assert subject_line(_digest()) == "AI News Digest, Tue 29 September 2026: AI story number 1"
    long_story = make_article(1, title="word " * 60)
    assert len(subject_line(_digest(top_stories=(long_story,)))) <= 110
    assert subject_line(_digest(top_stories=())).endswith("Today's AI news")


def test_published_pdf_url_only_inside_github_actions(monkeypatch):
    monkeypatch.setattr(config, "PUBLISH", True)
    monkeypatch.setenv("GITHUB_SERVER_URL", "https://github.com")
    monkeypatch.setenv("GITHUB_REPOSITORY", "me/ai-news-digest")
    monkeypatch.setenv("GITHUB_REF_NAME", "main")
    assert config.published_pdf_url("a.pdf") == "https://github.com/me/ai-news-digest/blob/main/reports/a.pdf"
    monkeypatch.setattr(config, "PUBLISH", False)
    assert config.published_pdf_url("a.pdf") is None


# --- Gmail SMTP ----------------------------------------------------------------

class FakeSMTP:
    """Stands in for smtplib.SMTP_SSL: records what would be sent, or raises on cue."""

    def __init__(self, fail_login=None, fail_send=None):
        self.fail_login, self.fail_send = fail_login, fail_send
        self.logins, self.sent, self.closed = [], [], False

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.closed = True

    def login(self, user, password):
        if self.fail_login:
            raise self.fail_login
        self.logins.append((user, password))

    def send_message(self, message):
        if self.fail_send:
            raise self.fail_send
        self.sent.append(message)


def test_sends_a_private_copy_to_each_recipient_over_one_login():
    smtp = FakeSMTP()
    mailer.send(_settings(), "Subject line", "<p>hi</p>", "hi", connect=lambda: smtp)
    assert smtp.logins == [("digest@gmail.com", "abcdabcdabcdabcd")]
    assert [m["To"] for m in smtp.sent] == ["me@example.com", "me2@example.org"]
    first = smtp.sent[0]
    assert first["From"] == "AI News Digest <digest@gmail.com>"
    assert first["Subject"] == "Subject line"
    assert first["Message-ID"].endswith("@gmail.com>")
    assert [part.get_content_type() for part in first.iter_parts()] == ["text/plain", "text/html"]
    assert smtp.closed


@pytest.mark.parametrize("settings, message", [
    (_settings(app_password=""), "GMAIL_APP_PASSWORD"),
    (_settings(sender="", recipients=()), "GMAIL_ADDRESS, EMAIL_TO"),
    (_settings(recipients=("not-an-email",)), r"Not a valid email address: no\*\*\*$"),
    (_settings(recipients=("jane.doe@gmail",)), r"Not a valid email address: ja\*\*\*@gmail$"),
])
def test_missing_or_bad_settings_fail_before_contacting_gmail(settings, message):
    with pytest.raises(mailer.EmailError, match=message):
        mailer.send(settings, "S", "h", "t", connect=lambda: pytest.fail("must not contact Gmail"))


def test_wrong_app_password_gets_a_clear_message():
    smtp = FakeSMTP(fail_login=smtplib.SMTPAuthenticationError(535, b"5.7.8 Username and Password not accepted"))
    with pytest.raises(mailer.EmailError, match="Gmail rejected the login.*app password"):
        mailer.send(_settings(), "S", "h", "t", connect=lambda: smtp)


def test_daily_limit_is_explained():
    smtp = FakeSMTP(fail_send=smtplib.SMTPDataError(550, b"5.4.5 Daily user sending limit exceeded"))
    with pytest.raises(mailer.EmailError, match="daily sending limit"):
        mailer.send(_settings(), "S", "h", "t", connect=lambda: smtp)


def test_refused_recipients_are_masked():
    refused = smtplib.SMTPRecipientsRefused({"jane.doe@gmail.com": (550, b"no such user")})
    with pytest.raises(mailer.EmailError) as caught:
        mailer.send(_settings(), "S", "h", "t", connect=lambda: FakeSMTP(fail_send=refused))
    assert "jane.doe" not in str(caught.value) and "ja***@gmail.com" in str(caught.value)


def test_other_smtp_errors_are_reported_with_addresses_masked():
    error = smtplib.SMTPDataError(554, b"message for jane.doe@gmail.com rejected")
    with pytest.raises(mailer.EmailError) as caught:
        mailer.send(_settings(), "S", "h", "t", connect=lambda: FakeSMTP(fail_send=error))
    assert "Gmail error 554" in str(caught.value)
    assert "jane.doe" not in str(caught.value)


def test_network_failure_is_reported():
    def down():
        raise TimeoutError("timed out")

    with pytest.raises(mailer.EmailError, match="Could not reach Gmail: TimeoutError"):
        mailer.send(_settings(), "S", "h", "t", connect=down)


def test_mask_and_redact_hide_most_of_the_address():
    assert mailer.mask(["jane.doe@gmail.com", "x@y.io"]) == "ja***@gmail.com, x***@y.io"
    assert mailer.redact("to jane.doe@gmail.com now") == "to ja***@gmail.com now"


def test_app_password_spaces_are_removed(monkeypatch):
    import importlib
    monkeypatch.setenv("GMAIL_APP_PASSWORD", "abcd efgh ijkl mnop")
    reloaded = importlib.reload(config)
    try:
        assert reloaded.GMAIL_APP_PASSWORD == "abcdefghijklmnop"
    finally:
        monkeypatch.delenv("GMAIL_APP_PASSWORD")
        importlib.reload(config)


def test_dashboard_link_appears_in_email_when_configured():
    url = "https://ai-news-digest.vercel.app/#2026-09-29"
    html = render_html(_digest(), dashboard_url=url)
    assert "Open in the dashboard" in html and url in html
    assert "Open in the dashboard" not in render_html(_digest())
    assert f"Dashboard: {url}" in render_text(_digest(), dashboard_url=url)
