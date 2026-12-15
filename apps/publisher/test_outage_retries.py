"""A platform outage must not fail a post after 36 minutes, nor publish it twice."""

from datetime import UTC, datetime, timedelta
from unittest.mock import MagicMock, patch

import httpx
import pytest
from django.utils import timezone

from apps.composer.models import PlatformPost, Post
from apps.publisher.engine import MAX_RETRIES, OUTAGE_RETRY_BACKOFF, PublishEngine
from apps.social_accounts.error_messages import PUBLISH_OUTAGE_MESSAGE, RESTRICTED_MESSAGE, is_restriction
from apps.social_accounts.models import SocialAccount
from apps.workspaces.models import Workspace
from providers.exceptions import APIError
from providers.recent_posts import match_recent_post

OUTAGE = APIError("Threads API error 503", status_code=503)


@pytest.fixture
def workspace(db, organization):
    return Workspace.objects.create(name="Outage WS", organization=organization)


def _row(workspace, platform="threads", retry_count=MAX_RETRIES, caption="Lunch is ready"):
    account = SocialAccount.objects.create(
        workspace=workspace,
        platform=platform,
        account_platform_id="1",
        account_name="a",
        oauth_access_token="t",
    )
    post = Post.objects.create(workspace=workspace, caption=caption)
    return PlatformPost.objects.create(
        post=post,
        social_account=account,
        status="publishing",
        retry_count=retry_count,
        first_attempted_at=timezone.now() - timedelta(minutes=40) if retry_count else None,
    )


def _attempt(row, *, error=OUTAGE, found=None):
    provider = MagicMock()
    if isinstance(found, Exception):
        provider.find_recent_post.side_effect = found
    else:
        provider.find_recent_post.return_value = found
    with (
        patch("apps.publisher.engine._provider_and_access_token", return_value=(provider, "t")),
        patch.object(PublishEngine, "_dispatch_to_provider", side_effect=error) as dispatch,
    ):
        PublishEngine()._publish_platform_post(row)
    row.refresh_from_db()
    return dispatch


@pytest.mark.django_db
def test_an_outage_is_retried_after_the_normal_ladder(workspace):
    row = _row(workspace)

    _attempt(row)

    assert (row.status, row.retry_count) == ("scheduled", MAX_RETRIES + 1)
    assert row.publish_error == PUBLISH_OUTAGE_MESSAGE
    wait = (row.next_retry_at - timezone.now()).total_seconds()
    assert OUTAGE_RETRY_BACKOFF[0] - 60 < wait <= OUTAGE_RETRY_BACKOFF[0]


@pytest.mark.django_db
def test_a_rejection_still_fails_after_the_normal_ladder(workspace):
    row = _row(workspace)

    _attempt(row, error=APIError("Threads API error 400", status_code=400))

    assert row.status == "failed"


@pytest.mark.django_db
def test_a_post_that_did_go_out_is_not_sent_again(workspace):
    row = _row(workspace, retry_count=1)

    dispatch = _attempt(row, found="th-123")

    dispatch.assert_not_called()
    assert (row.status, row.platform_post_id) == ("published", "th-123")


@pytest.mark.django_db
def test_during_a_long_outage_nothing_is_sent_blind(workspace):
    row = _row(workspace, retry_count=MAX_RETRIES + 1)

    dispatch = _attempt(row, found=OUTAGE)

    dispatch.assert_not_called()
    assert (row.status, row.retry_count) == ("scheduled", MAX_RETRIES + 2)


@pytest.mark.django_db
def test_a_platform_that_cannot_be_asked_only_waits_when_nothing_was_sent(workspace):
    sent_maybe = _row(workspace, platform="linkedin_personal")
    _attempt(sent_maybe)
    assert sent_maybe.status == "failed"

    sent_maybe.social_account.delete()
    never_sent = _row(workspace, platform="linkedin_personal")
    _attempt(never_sent, error=httpx.ConnectError("no route"))
    assert never_sent.status == "scheduled"


def test_matching_ignores_rewrapping_and_older_posts():
    since = datetime(2026, 12, 15, 4, 0, tzinfo=UTC)
    posts = [
        ("old", "Lunch is ready", "2026-12-14T04:00:00+0000"),
        ("new", "Lunch is\nready ", "2026-12-15T04:00:05+0000"),
    ]

    assert match_recent_post(posts, text="Lunch is ready", since=since) == "new"
    assert match_recent_post(posts, text="Dinner", since=since) is None
    assert match_recent_post(posts, text="   ", since=since) is None


@pytest.mark.django_db
def test_a_blocked_account_is_not_retried_or_told_to_reconnect(workspace):
    row = _row(workspace, retry_count=0)
    body = {"error": {"code": 368, "message": "You have been temporarily blocked from posting."}}

    _attempt(row, error=APIError("Threads API error 400", status_code=400, raw_response=body))

    assert (row.status, row.retry_count) == ("failed", 0)
    assert row.publish_error == RESTRICTED_MESSAGE
    assert row.publish_error_reason == "You have been temporarily blocked from posting."


@pytest.mark.parametrize(
    ("message", "restricted"),
    [
        ("Your account has been temporarily restricted", True),
        ("User is in a checkpoint", True),
        ("AccountTakedown: account has been suspended", True),
        ("Comments are disabled for this post", False),
        ("This endpoint is restricted", False),
    ],
)
def test_which_reasons_count_as_a_restriction(message, restricted):
    exc = APIError("x", status_code=400, raw_response={"error": {"message": message}})

    assert is_restriction(exc) is restricted
