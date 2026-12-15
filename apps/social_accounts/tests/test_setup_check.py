"""The Meta setup check names what is missing."""

import pytest
from django.urls import reverse

from apps.members.models import OrgMembership, WorkspaceMembership
from apps.social_accounts.models import PlatformVisibility, SocialAccount
from apps.workspaces.models import Workspace


@pytest.mark.django_db
def test_setup_check_lists_what_is_missing(client, user, organization, settings):
    settings.PLATFORM_CREDENTIALS_FROM_ENV = {"threads": {"app_id": "1", "app_secret": "2"}}
    settings.APP_URL = "http://studio.example.com"
    settings.FACEBOOK_WEBHOOK_VERIFY_TOKEN = ""
    workspace = Workspace.objects.create(name="ws", organization=organization)
    OrgMembership.objects.filter(user=user).delete()
    OrgMembership.objects.create(user=user, organization=organization, org_role="owner")
    WorkspaceMembership.objects.create(user=user, workspace=workspace, workspace_role="owner")
    SocialAccount.objects.create(
        workspace=workspace,
        platform="threads",
        account_platform_id="1",
        account_name="Brand",
        connection_status="connected",
        missing_scopes=["threads_manage_insights"],
    )
    client.force_login(user)

    page = client.get(reverse("social_accounts:setup_check", args=[workspace.id])).content.decode()

    assert "APP_URL must start with https://" in page
    assert "Set PLATFORM_FACEBOOK_APP_ID / _SECRET" in page
    assert "Set FACEBOOK_WEBHOOK_VERIFY_TOKEN" in page
    assert "/social-accounts/callback/threads/" in page
    assert "Connected without threads_manage_insights." in page


@pytest.mark.django_db
def test_platforms_can_be_hidden_from_the_environment(settings):
    settings.HIDDEN_PLATFORMS = ["instagram_login"]

    assert "instagram_login" not in dict(PlatformVisibility.visible_choices())
    assert "instagram" in dict(PlatformVisibility.visible_choices())
