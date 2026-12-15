"""Disconnecting can keep the account's history."""

from datetime import timedelta
from unittest.mock import patch

import pytest
from django.urls import reverse
from django.utils import timezone

from apps.composer.models import PlatformPost, Post
from apps.members.models import OrgMembership, WorkspaceMembership
from apps.social_accounts.models import SocialAccount
from apps.social_accounts.views import _create_or_update_account
from apps.workspaces.models import Workspace
from providers.types import AccountProfile


@pytest.mark.django_db
def test_disconnect_keeps_history_and_reconnect_restores_the_account(client, user, organization):
    workspace = Workspace.objects.create(name="ws", organization=organization)
    OrgMembership.objects.filter(user=user).delete()
    OrgMembership.objects.create(user=user, organization=organization, org_role="owner")
    WorkspaceMembership.objects.create(user=user, workspace=workspace, workspace_role="owner")
    account = SocialAccount.objects.create(
        workspace=workspace, platform="threads", account_platform_id="th", account_name="Brand", oauth_access_token="t"
    )
    sent = PlatformPost.objects.create(
        post=Post.objects.create(workspace=workspace, caption="sent"), social_account=account, status="published"
    )
    waiting = PlatformPost.objects.create(
        post=Post.objects.create(workspace=workspace, caption="waiting"),
        social_account=account,
        status="scheduled",
        scheduled_at=timezone.now() + timedelta(days=1),
    )
    client.force_login(user)

    with patch("providers.get_provider"):
        client.post(reverse("social_accounts:disconnect", args=[workspace.id, account.id]), {"keep_history": "1"})

    account.refresh_from_db()
    assert account.archived_at and account.oauth_access_token == ""
    assert account.connection_status == "disconnected"
    sent.refresh_from_db()
    waiting.refresh_from_db()
    assert (sent.status, waiting.status) == ("published", "draft")

    again = _create_or_update_account(
        workspace_id=workspace.id,
        platform="threads",
        profile=AccountProfile(platform_id="th", name="Brand", handle="brand"),
        access_token="fresh",
    )
    assert again.pk == account.pk
    assert again.archived_at is None and again.connection_status == "connected"
