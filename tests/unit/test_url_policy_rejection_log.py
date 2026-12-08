"""The ingest refusal log line names the field and nothing of the URL."""

import logging

import pytest

from src.admin.utils.url_policy import EgressUrlRefused, require_allowed_url


def test_rejection_log_omits_the_url(caplog):
    caplog.set_level(logging.WARNING, logger="src.admin.utils.url_policy")

    url = "https://user:hunter2@169.254.169.254/services/T0/B0/xoxb-secret?token=abc#frag"
    with pytest.raises(EgressUrlRefused):
        require_allowed_url(url, "Slack webhook URL")

    messages = [r.getMessage() for r in caplog.records if r.name == "src.admin.utils.url_policy"]
    assert messages == ["[SECURITY] Rejected Slack webhook URL at ingest: refused by outbound egress policy"]
    for secret in ("169.254.169.254", "user", "hunter2", "xoxb-secret", "token", "abc", "frag"):
        assert secret not in messages[0]
