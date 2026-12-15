"""The cross-workspace calendar renders, on the organisation's clock."""

from datetime import UTC, datetime

import pytest
from django.urls import reverse

from apps.composer.models import PlatformPost, Post
from apps.members.models import OrgMembership, WorkspaceMembership
from apps.social_accounts.models import SocialAccount
from apps.workspaces.models import Workspace


@pytest.mark.django_db
@pytest.mark.parametrize("view", ["month", "week", "day"])
def test_the_organisation_calendar_renders(client, user, organization, view):
    organization.default_timezone = "Asia/Kuala_Lumpur"
    organization.save()
    OrgMembership.objects.filter(user=user).delete()
    OrgMembership.objects.create(user=user, organization=organization, org_role="owner")
    workspace = Workspace.objects.create(organization=organization, name="ws")
    WorkspaceMembership.objects.create(user=user, workspace=workspace, workspace_role="owner")
    account = SocialAccount.objects.create(
        workspace=workspace, platform="threads", account_platform_id="1", account_name="Brand"
    )
    post = Post.objects.create(workspace=workspace, caption="On the calendar")
    PlatformPost.objects.create(
        post=post, social_account=account, status="scheduled", scheduled_at=datetime(2026, 12, 4, 23, 0, tzinfo=UTC)
    )
    client.force_login(user)
    url = reverse("organizations:cross_workspace_calendar")

    # With and without a date: the two ways "today" is worked out.
    assert client.get(url, {"view": view}).status_code == 200
    response = client.get(url, {"view": view, "date": "2026-12-05"})

    assert response.status_code == 200
    assert "On the calendar" in response.content.decode()
