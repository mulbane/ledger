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


def test_shortened_titles_and_lines_never_stop_mid_phrase():
    from ledger.rules import first_clause, short_title

    assert short_title("List what's on staging but not in the repo") == "List what's on staging"
    assert short_title("Fix rounding on invoice totals") == "Fix rounding on invoice totals"
    nxt = (
        "Get PR #12 reviewed; then turn on the webhook retries for every merchant and check "
        "one retry reaches the invoice service"
    )
    assert first_clause(nxt) == "Get PR #12 reviewed."
    long = (
        "Turn on the webhook retries for every merchant in both regions, check one retry "
        "reaches the invoice service and post the result to the team channel for review"
    )
    assert first_clause(long) == (
        "Turn on the webhook retries for every merchant in both regions, check one retry "
        "reaches the invoice service."
    )
    assert first_clause("Keep going on the offline cache") == "Keep going on the offline cache."


def test_a_title_said_as_what_you_were_doing():
    from ledger.rules import as_doing

    assert as_doing("Enable SSH over SSM for admins") == "enabling SSH over SSM for admins"
    assert as_doing("Recreate prod from the repo") == "recreating prod from the repo"
    assert as_doing("Set up CI") == "setting up CI"
    assert as_doing("Cache the order list") == "caching the order list"
    assert as_doing("Push notifications for orders") == "pushing notifications for orders"
    assert as_doing("Protect release packages") == "protecting release packages"
    assert as_doing("Production deploy") == "Production deploy"
    assert as_doing("Okta sync fills groups") == "Okta sync fills groups"
    assert as_doing("CI release install") == "CI release install"


def test_roles_shown_with_names_only_where_listed():
    from ledger.rules import with_names

    people = {"platform owner": "Sam", "CISO": "Lee", "team lead": "Priya"}
    text = (
        "Waits on the platform owner; the ciso and the Team Lead disagree. "
        "Platform owner (Sam) said so."
    )
    assert with_names(text, people) == (
        "Waits on the platform owner (Sam); the ciso (Lee) and the Team Lead (Priya) disagree. "
        "Platform owner (Sam) said so."
    )
    assert with_names("Ask TechOps.", people) == "Ask TechOps."
    assert with_names("Ask the platform owner.", {}) == "Ask the platform owner."
