"""A failed post reaches Telegram, naming the account, the time and the reason."""

from datetime import UTC, datetime
from unittest.mock import patch

import httpx
import pytest
from django.urls import reverse

from apps.composer.models import PlatformPost, Post
from apps.members.models import OrgMembership, WorkspaceMembership
from apps.notifications.engine import _resolve_channels, notify
from apps.notifications.models import (
    AlertDestination,
    DeliveryStatus,
    EventType,
    NotificationDelivery,
)
from apps.publisher.engine import PublishEngine
from apps.social_accounts.models import SocialAccount
from apps.workspaces.models import Workspace

TOKEN = "123456:AAHdqTcvCH1vGWJxfSeofSAs0K5PALDsaw"


@pytest.fixture
def telegram(user):
    return AlertDestination.objects.create(user=user, telegram_bot_token=TOKEN, telegram_chat_id="42")


def _ok(*args, **kwargs):
    return httpx.Response(200)


@pytest.mark.django_db
def test_without_an_address_nothing_extra_is_sent(user):
    assert _resolve_channels(user, EventType.POST_FAILED) == ["in_app", "email"]


@pytest.mark.django_db
def test_a_failed_post_sends_a_telegram_message(user, organization, telegram):
    organization.default_timezone = "Asia/Kuala_Lumpur"
    organization.save()
    workspace = Workspace.objects.create(organization=organization, name="ws")
    account = SocialAccount.objects.create(
        workspace=workspace, platform="threads", account_platform_id="1", account_name="Brand"
    )
    post = Post.objects.create(workspace=workspace, author=user, caption="Lunch is ready")
    row = PlatformPost.objects.create(
        post=post, social_account=account, status="publishing", scheduled_at=datetime(2026, 12, 7, 4, 30, tzinfo=UTC)
    )

    with patch("apps.notifications.alerts.httpx.post", side_effect=_ok) as post_call:
        PublishEngine()._fail_permanently(
            row, "boom", user_message="The platform rejected this post.", reason_text="Media not found"
        )

    url = post_call.call_args.args[0]
    text = post_call.call_args.kwargs["json"]["text"]
    assert url == f"https://api.telegram.org/bot{TOKEN}/sendMessage"
    for expected in ("Brand", "07 Dec 2026 12:30", "Asia/Kuala_Lumpur", "Media not found", "Lunch is ready"):
        assert expected in text


@pytest.mark.django_db
def test_an_error_never_contains_the_token(user, telegram):
    with patch("apps.notifications.alerts.httpx.post", side_effect=httpx.ConnectError(f"bot{TOKEN} unreachable")):
        notify(user, EventType.POST_FAILED, title="failed")

    delivery = NotificationDelivery.objects.get(channel="telegram")
    assert delivery.status != DeliveryStatus.DELIVERED
    assert delivery.error_message == "Telegram could not be reached"


@pytest.mark.django_db
def test_the_preferences_page_saves_addresses_without_echoing_secrets(client, user, organization):
    OrgMembership.objects.filter(user=user).delete()
    OrgMembership.objects.create(user=user, organization=organization, org_role="owner")
    WorkspaceMembership.objects.filter(user=user).delete()
    client.force_login(user)
    url = reverse("notifications:preferences")

    client.post(url, {"telegram_bot_token": TOKEN, "telegram_chat_id": "42", "webhook_url": "http://127.0.0.1/x"})

    destination = AlertDestination.objects.get(user=user)
    assert destination.telegram_bot_token == TOKEN
    assert destination.webhook_url == ""
    assert TOKEN not in client.get(url).content.decode()

    client.post(url, {"remove_telegram": "on"})
    destination.refresh_from_db()
    assert destination.telegram_bot_token == ""


@pytest.mark.django_db
def test_a_users_webhook_is_signed_with_their_own_secret(user, settings):
    destination = AlertDestination.objects.create(user=user, webhook_url="https://example.com/hook")
    with (
        patch("apps.common.validators.is_safe_url", return_value=True),
        patch("httpx.post", return_value=httpx.Response(200)) as post_call,
    ):
        notify(user, EventType.POST_FAILED, title="failed")

    import hashlib
    import hmac

    body = post_call.call_args.kwargs["content"]
    expected = hmac.new(destination.webhook_secret.encode(), body, hashlib.sha256).hexdigest()
    assert post_call.call_args.kwargs["headers"]["X-Signature-256"] == f"sha256={expected}"
    assert destination.webhook_secret != settings.SECRET_KEY
