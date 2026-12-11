"""The content check and ticket ids. No database."""

import re

import pytest

from ledger.rules import TRACKER_ID, sensitive


@pytest.mark.parametrize(
    "text",
    [
        "key AKIAABCDEFGHIJKLMNOP here",
        "-----BEGIN OPENSSH PRIVATE KEY-----",
        "ghp_" + "a" * 36,
        "github_pat_11ABCDEFG0123456789",
        "xoxb-12345678-abcdef",
        "sk-ant-api03-abcdefghijkl",
        "lin_api_abcdefghijklmnop",
        "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.x",
        "account 123456789012",
        "arn:aws:iam::x:role/y",
    ],
)
def test_sensitive_text_is_named_never_echoed(text):
    rule = sensitive(text)
    assert rule and text not in rule


@pytest.mark.parametrize(
    "text",
    [
        "Fix the retry loop in the sampler",
        "ABC-123 needs a second reviewer",
        "phone 1234567890",  # 10 digits
        "version 1.123456789012",  # part of a longer number
        "13-digit 1234567890123",
        "skip the AKIA prefix check",
        "the arn of a fish",
        "sk-short",
    ],
)
def test_ordinary_text_passes(text):
    assert sensitive(text) is None


def test_extra_patterns_extend_the_check():
    extra = (("an internal hostname", re.compile(r"\b[a-z0-9-]+\.corp\.example\b")),)
    assert sensitive("deploy to build-01.corp.example", extra) == "an internal hostname"
    assert sensitive("deploy to build-01.corp.example") is None


def test_tracker_ids():
    for ok in ("ABC-123", "ACME-1", "A1-999999"):
        assert TRACKER_ID.match(ok)
    for bad in ("abc-123", "ABC123", "ABC-", "TOOLONGTEAM1-1", "#12"):
        assert not TRACKER_ID.match(bad)
