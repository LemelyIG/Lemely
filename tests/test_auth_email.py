"""EmailProvider behaviour: the mock, the Resend sender, and the deps wiring.

The ``delivers_out_of_band`` contract is the load-bearing assertion in this
file. It is what decides whether the auth routes may hand a live verification
or reset link back through the API, so each provider is pinned to its value
here rather than left implied by the class it happens to be.
"""

from __future__ import annotations

import json
import logging
import re

import httpx
import pytest

from lemely.auth.email import (
    MockEmailProvider,
    ResendEmailProvider,
    _render_waitlist_confirmation,
)
from lemely.runtime.config import EmailSettings, Settings
from lemely.runtime.errors import ExternalServiceError
from lemely.web.deps import _build_email_provider

VERIFY_LINK = "https://lemelyig.com/verify-email/abc123"
# DS15's typed code, sent beside the link in the same mail. These tests were
# written against the two-argument `send_verification`; the Protocol required
# a third from the moment DS15 landed, and #220's provider never caught up.
VERIFY_CODE = "123456"
RESET_LINK = "https://lemelyig.com/reset-password/xyz789"


def test_mock_provider_does_not_deliver_out_of_band() -> None:
    """The mock is the sole condition under which the API may surface a link."""
    assert MockEmailProvider().delivers_out_of_band is False


def test_mock_provider_logs_the_verification_link_and_code(
    caplog: pytest.LogCaptureFixture,
) -> None:
    provider = MockEmailProvider()
    with caplog.at_level(logging.INFO, logger="lemely.auth.email"):
        provider.send_verification("student@example.com", "https://app/verify-email/abc", "123456")
    assert "student@example.com" in caplog.text
    assert "https://app/verify-email/abc" in caplog.text
    assert "123456" in caplog.text


def test_mock_provider_logs_the_reset_link(caplog: pytest.LogCaptureFixture) -> None:
    provider = MockEmailProvider()
    with caplog.at_level(logging.INFO, logger="lemely.auth.email"):
        provider.send_password_reset("student@example.com", "https://app/reset/xyz")
    assert "https://app/reset/xyz" in caplog.text


# --------------------------------------------------------------------------
# ResendEmailProvider
# --------------------------------------------------------------------------


def _settings(**overrides: object) -> EmailSettings:
    """An ``[email]`` config with a key present, so the real provider is buildable."""
    base: dict[str, object] = {"api_key": "re_test_key", "from_address": "noreply@lemelyig.com"}
    base.update(overrides)
    return EmailSettings(**base)  # type: ignore[arg-type]


def _provider(
    handler: object,
    settings: EmailSettings | None = None,
) -> tuple[ResendEmailProvider, list[httpx.Request]]:
    """Build a provider whose HTTP goes to ``handler`` instead of the network."""
    seen: list[httpx.Request] = []

    def _record(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return handler(request)  # type: ignore[operator]

    client = httpx.Client(transport=httpx.MockTransport(_record))
    return ResendEmailProvider(settings or _settings(), client=client), seen


def _ok(_: httpx.Request) -> httpx.Response:
    return httpx.Response(200, json={"id": "msg_abc123"})


def test_resend_provider_delivers_out_of_band() -> None:
    """A real sender must suppress the API's dev-link affordance."""
    provider, _ = _provider(_ok)
    assert provider.delivers_out_of_band is True


def test_resend_provider_requires_an_api_key() -> None:
    """Building without a key is a wiring bug, not a runtime state."""
    with pytest.raises(ValueError, match="requires \\[email\\] api_key"):
        ResendEmailProvider(EmailSettings())


def test_verification_send_posts_the_expected_request() -> None:
    provider, seen = _provider(_ok)
    provider.send_verification("student@example.com", VERIFY_LINK, VERIFY_CODE)

    assert len(seen) == 1
    request = seen[0]
    assert request.method == "POST"
    assert str(request.url) == "https://api.resend.com/emails"
    assert request.headers["Authorization"] == "Bearer re_test_key"

    body = json.loads(request.content)
    assert body["from"] == "Lemely <noreply@lemelyig.com>"
    assert body["to"] == ["student@example.com"]
    assert body["subject"] == "Verify your Lemely email address"
    # Both parts carry the link: a text-only reader must be able to act on it.
    assert VERIFY_LINK in body["html"]
    assert VERIFY_LINK in body["text"]


def test_password_reset_send_is_a_distinct_mail() -> None:
    """The two purposes must not be indistinguishable to a recipient."""
    provider, seen = _provider(_ok)
    provider.send_password_reset("student@example.com", RESET_LINK)

    body = json.loads(seen[0].content)
    assert body["subject"] == "Reset your Lemely password"
    assert RESET_LINK in body["text"]
    assert "your current password still works" in body["text"]


def test_reply_to_is_omitted_when_unset_and_sent_when_set() -> None:
    provider, seen = _provider(_ok)
    provider.send_verification("student@example.com", VERIFY_LINK, VERIFY_CODE)
    assert "reply_to" not in json.loads(seen[0].content)

    provider, seen = _provider(_ok, _settings(reply_to="support@lemelyig.com"))
    provider.send_verification("student@example.com", VERIFY_LINK, VERIFY_CODE)
    assert json.loads(seen[0].content)["reply_to"] == "support@lemelyig.com"


def test_mock_provider_logs_a_contact_message_without_its_body(
    caplog: pytest.LogCaptureFixture,
) -> None:
    with caplog.at_level(logging.INFO, logger="lemely.auth.email"):
        MockEmailProvider().send_contact_message("visitor@example.com", "secret question")
    assert "visitor@example.com" in caplog.text
    assert "secret question" not in caplog.text


def test_contact_message_goes_to_contact_address_with_visitor_reply_to() -> None:
    provider, seen = _provider(_ok, _settings(reply_to="support@lemelyig.com"))
    provider.send_contact_message("visitor@example.com", "How do I join?")

    body = json.loads(seen[0].content)
    assert body["to"] == ["contact@lemelyig.com"]
    # The visitor wins over the configured [email] reply_to.
    assert body["reply_to"] == "visitor@example.com"
    assert body["subject"] == "Landing page question from visitor@example.com"
    assert "How do I join?" in body["text"]


@pytest.mark.parametrize(
    ("overrides", "expected"),
    [({}, "alerts@lemelyig.com"), ({"alert_address": "alerts@example.com"}, "alerts@example.com")],
)
def test_admin_alert_goes_to_alerts_mailbox_and_never_contact_address(
    overrides: dict[str, str], expected: str
) -> None:
    provider, seen = _provider(_ok, _settings(contact_address="contact@example.com", **overrides))
    provider.send_admin_alert("Automation\nalert", "<private>\nSecond line", idempotency_key="k-1")

    assert seen[0].headers["Idempotency-Key"] == "k-1"
    body = json.loads(seen[0].content)
    assert body["to"] == [expected]
    assert body["subject"] == "Automation alert"
    assert body["text"] == "<private>\nSecond line"
    assert "&lt;private&gt;\nSecond line" in body["html"]
    assert "white-space:pre-wrap" in body["html"]


def test_team_digest_still_goes_to_contact_address() -> None:
    provider, seen = _provider(
        _ok, _settings(contact_address="contact@example.com", alert_address="alerts@example.com")
    )
    provider.send_team_digest("Waitlist\n digest", "Counts: <4>")

    assert "Idempotency-Key" not in seen[0].headers
    body = json.loads(seen[0].content)
    assert body["to"] == ["contact@example.com"]
    assert body["subject"] == "Waitlist digest"
    assert body["text"] == "Counts: <4>"
    assert "Counts: &lt;4&gt;" in body["html"]


def test_mock_admin_alert_logs_subject_and_length_only(caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.INFO, logger="lemely.auth.email"):
        MockEmailProvider().send_admin_alert(
            "Automation alert", "private body", idempotency_key="k-1"
        )
    assert "Automation alert" in caplog.text
    assert "12 characters" in caplog.text
    assert "private body" not in caplog.text


def _conflict(name: str) -> object:
    def handler(_: httpx.Request) -> httpx.Response:
        return httpx.Response(409, json={"statusCode": 409, "name": name, "message": "x"})

    return handler


def test_admin_alert_already_accepted_under_its_key_counts_as_sent() -> None:
    """Resend answers 409 invalid_idempotent_request only after it accepted that key."""
    provider, seen = _provider(_conflict("invalid_idempotent_request"))
    provider.send_admin_alert("Automation alert", "Body", idempotency_key="k-1")
    assert len(seen) == 1


@pytest.mark.parametrize("name", ["concurrent_idempotent_requests", "conflict"])
def test_admin_alert_other_conflicts_are_failures(name: str) -> None:
    provider, _ = _provider(_conflict(name))
    with pytest.raises(ExternalServiceError):
        provider.send_admin_alert("Automation alert", "Body", idempotency_key="k-1")


def test_admin_alert_non_409_with_the_accepted_name_is_a_failure() -> None:
    def handler(_: httpx.Request) -> httpx.Response:
        return httpx.Response(400, json={"statusCode": 400, "name": "invalid_idempotent_request"})

    provider, _ = _provider(handler)
    with pytest.raises(ExternalServiceError):
        provider.send_admin_alert("Automation alert", "Body", idempotency_key="k-1")


def test_a_conflict_without_a_key_is_a_failure() -> None:
    provider, _ = _provider(_conflict("invalid_idempotent_request"))
    with pytest.raises(ExternalServiceError):
        provider.send_team_digest("Digest", "Body")


def test_contact_message_escapes_html_and_keeps_line_breaks() -> None:
    provider, seen = _provider(_ok)
    provider.send_contact_message("visitor@example.com", "<script>alert(1)</script>\nsecond line")

    html_body = json.loads(seen[0].content)["html"]
    assert "<script>" not in html_body
    assert "&lt;script&gt;" in html_body
    assert "<br>" in html_body


def test_contact_message_subject_has_no_header_injection() -> None:
    provider, seen = _provider(_ok)
    provider.send_contact_message("a@example.com\r\nBcc: evil@example.com", "hi")

    subject = json.loads(seen[0].content)["subject"]
    assert "\r" not in subject
    assert "\n" not in subject


def test_link_is_html_escaped_in_the_html_part() -> None:
    """A query string must not break out of the href attribute."""
    provider, seen = _provider(_ok)
    provider.send_verification("student@example.com", "https://lemelyig.com/v?a=1&b=2", VERIFY_CODE)

    body = json.loads(seen[0].content)
    assert 'href="https://lemelyig.com/v?a=1&amp;b=2"' in body["html"]
    # The text part is not markup and keeps the URL usable verbatim.
    assert "https://lemelyig.com/v?a=1&b=2" in body["text"]


# A frontend route is what AuthService mints; an inbox needs a URL.
RELATIVE_VERIFY = "/verify-email/abc123"
RELATIVE_RESET = "/reset/xyz789"


def test_a_relative_link_is_made_absolute_before_it_is_sent() -> None:
    """Regression: the emailed link must never be a bare frontend route.

    ``AuthService._mint_verification_link`` returns ``/verify-email/<token>``
    — correct for the SPA, meaningless in an inbox. Shipped as-is, a mail
    client resolved that root-relative href against no base and produced
    ``http:///verify-email/<token>``: an empty-host URL that no browser can
    reach, reported from a real inbox. The provider must join the configured
    origin on first.
    """
    provider, seen = _provider(_ok)
    provider.send_verification("student@example.com", RELATIVE_VERIFY, VERIFY_CODE)

    body = json.loads(seen[0].content)
    expected = "https://lemelyig.com/verify-email/abc123"
    assert expected in body["text"]
    assert f'href="{expected}"' in body["html"]
    # The exact shape of the bug, asserted directly rather than implied.
    assert "http:///" not in body["html"]
    assert "http:///" not in body["text"]


def test_a_relative_reset_link_is_made_absolute_too() -> None:
    """The reset mail carries the same defect if only verification is fixed."""
    provider, seen = _provider(_ok)
    provider.send_password_reset("student@example.com", RELATIVE_RESET)

    body = json.loads(seen[0].content)
    assert "https://lemelyig.com/reset/xyz789" in body["text"]
    assert "http:///" not in body["html"]


def test_the_origin_is_configurable_per_environment() -> None:
    """Staging must mail staging links, not production ones."""
    provider, seen = _provider(_ok, _settings(app_base_url="https://staging.lemelyig.com"))
    provider.send_verification("student@example.com", RELATIVE_VERIFY, VERIFY_CODE)

    body = json.loads(seen[0].content)
    assert "https://staging.lemelyig.com/verify-email/abc123" in body["text"]
    assert "https://lemelyig.com/verify-email" not in body["text"]


def test_an_already_absolute_link_is_not_double_prefixed() -> None:
    """Joining must be idempotent, so a caller that mints full URLs still works."""
    provider, seen = _provider(_ok)
    provider.send_verification("student@example.com", VERIFY_LINK, VERIFY_CODE)

    body = json.loads(seen[0].content)
    assert VERIFY_LINK in body["text"]
    assert "lemelyig.com/https" not in body["text"]
    assert body["text"].count("https://") == 1


def test_rejected_send_raises_with_status_and_body() -> None:
    """ "422" alone never fixed a sender problem; the reason must survive."""

    def _rejected(_: httpx.Request) -> httpx.Response:
        return httpx.Response(422, text="The lemelyig.com domain is not verified.")

    provider, _ = _provider(_rejected)
    with pytest.raises(ExternalServiceError) as excinfo:
        provider.send_verification("student@example.com", VERIFY_LINK, VERIFY_CODE)

    message = str(excinfo.value)
    assert "422" in message
    assert "domain is not verified" in message
    assert "student@example.com" in message


def test_transport_failure_raises_external_service_error() -> None:
    """A connection error is reported as a delivery failure, not a crash."""

    def _boom(_: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused")

    provider, _ = _provider(_boom)
    expected = re.escape("Email delivery to student@example.com failed")
    with pytest.raises(ExternalServiceError, match=expected):
        provider.send_verification("student@example.com", VERIFY_LINK, VERIFY_CODE)


def test_the_live_link_is_never_logged(caplog: pytest.LogCaptureFixture) -> None:
    """The whole point of a real sender is that the credential reaches only the inbox."""
    provider, _ = _provider(_ok)
    with caplog.at_level(logging.DEBUG, logger="lemely.auth.email"):
        provider.send_verification("student@example.com", VERIFY_LINK, VERIFY_CODE)

    assert VERIFY_LINK not in caplog.text
    assert "msg_abc123" in caplog.text  # the traceable id is kept


def test_success_with_an_unexpected_body_still_succeeds() -> None:
    """A 2xx means the mail was accepted; an odd body must not undo that."""

    def _odd(_: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text="not json")

    provider, _ = _provider(_odd)
    provider.send_verification("student@example.com", VERIFY_LINK, VERIFY_CODE)  # does not raise


# --------------------------------------------------------------------------
# deps wiring — the credential, not an environment name, picks the provider
# --------------------------------------------------------------------------


def test_deps_wires_the_mock_when_no_key_is_configured() -> None:
    provider = _build_email_provider(Settings())
    assert isinstance(provider, MockEmailProvider)
    assert provider.delivers_out_of_band is False


def test_deps_wires_resend_when_a_key_is_configured() -> None:
    settings = Settings(email=_settings())
    provider = _build_email_provider(settings)
    assert isinstance(provider, ResendEmailProvider)
    assert provider.delivers_out_of_band is True
    provider.close()


def test_waitlist_confirmation_goes_to_the_applicant_with_an_absolute_link() -> None:
    provider, seen = _provider(_ok, _settings(app_base_url="https://staging.lemelyig.com"))
    provider.send_waitlist_confirmation("sara@example.com", "/waitlist/confirm?token=abc_-1&x=2")

    body = json.loads(seen[0].content)
    link = "https://staging.lemelyig.com/waitlist/confirm?token=abc_-1&x=2"
    assert body["to"] == ["sara@example.com"]
    assert body["subject"] == "Confirm your spot on the Lemely waitlist"
    assert link in body["text"]
    assert (
        'href="https://staging.lemelyig.com/waitlist/confirm?token=abc_-1&amp;x=2"' in body["html"]
    )
    assert "http:///" not in body["html"] + body["text"]


def test_mock_provider_logs_the_waitlist_confirmation_link(
    caplog: pytest.LogCaptureFixture,
) -> None:
    with caplog.at_level(logging.INFO, logger="lemely.auth.email"):
        MockEmailProvider().send_waitlist_confirmation("a@example.com", "/waitlist/confirm?token=t")
    assert "/waitlist/confirm?token=t" in caplog.text


def test_waitlist_confirmation_renderer_contract() -> None:
    link = "https://lemelyig.com/waitlist/confirm?token=a-b_c&x=<1>"
    subject, html_body, text_body = _render_waitlist_confirmation(
        link, app_base_url="https://lemelyig.com"
    )

    escaped = "https://lemelyig.com/waitlist/confirm?token=a-b_c&amp;x=&lt;1&gt;"
    assert subject == "Confirm your spot on the Lemely waitlist"
    assert f'href="{escaped}"' in html_body
    assert html_body.count(escaped) >= 2  # the button and the visible fallback text
    assert "<1>" not in html_body  # never the raw link
    assert link in text_body
    assert subject in text_body
    # The link-only call stays valid, and the output carries no other applicant data.
    assert _render_waitlist_confirmation(link)[0] == subject
    for forbidden in ("@example.com", "phone", "token=a-b_c&x"):
        assert forbidden not in html_body.replace(escaped, "")
