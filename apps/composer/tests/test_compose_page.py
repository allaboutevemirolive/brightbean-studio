"""The composer page: header, channel avatars, caption tabs, and a channel's own caption."""

import pytest
from django.urls import reverse
from django.utils import timezone

from apps.accounts.models import User
from apps.composer.models import PlatformPost, Post
from apps.members.models import OrgMembership, WorkspaceMembership
from apps.organizations.models import Organization
from apps.social_accounts.models import SocialAccount
from apps.workspaces.models import Workspace


@pytest.fixture
def workspace(db):
    org = Organization.objects.create(name="Compose Org")
    return Workspace.objects.create(organization=org, name="Compose WS", timezone="UTC")


@pytest.fixture
def user(workspace):
    user = User.objects.create_user(email="compose@example.com", password="testpass123", tos_accepted_at=timezone.now())
    OrgMembership.objects.create(user=user, organization=workspace.organization, org_role=OrgMembership.OrgRole.OWNER)
    WorkspaceMembership.objects.create(
        user=user, workspace=workspace, workspace_role=WorkspaceMembership.WorkspaceRole.OWNER
    )
    return user


@pytest.fixture
def owner_client(client, user):
    client.force_login(user)
    return client


def _account(workspace, platform, name):
    return SocialAccount.objects.create(
        workspace=workspace,
        platform=platform,
        account_platform_id=f"{platform}-{name}",
        account_name=name,
        oauth_access_token="token",
        connection_status=SocialAccount.ConnectionStatus.CONNECTED,
    )


@pytest.fixture
def instagram(workspace):
    return _account(workspace, "instagram", "Sky")


@pytest.fixture
def linkedin(workspace):
    return _account(workspace, "linkedin_company", "Biz")


def _draft(workspace, user, *accounts, overrides=None):
    post = Post.objects.create(workspace=workspace, author=user, caption="Shared caption")
    for account in accounts:
        PlatformPost.objects.create(
            post=post,
            social_account=account,
            status=PlatformPost.Status.DRAFT,
            platform_specific_caption=(overrides or {}).get(account),
        )
    return post


def _new_url(workspace):
    return reverse("composer:compose", kwargs={"workspace_id": workspace.id})


def _edit_url(workspace, post):
    return reverse("composer:compose_edit", kwargs={"workspace_id": workspace.id, "post_id": post.id})


@pytest.mark.django_db
def test_a_channels_own_caption_is_passed_to_the_editor(owner_client, workspace, user, instagram, linkedin):
    post = _draft(workspace, user, instagram, linkedin, overrides={instagram: "Insta only #coffee"})
    response = owner_client.get(_edit_url(workspace, post))
    saved = response.context["existing_overrides"]
    assert saved[str(instagram.id)]["caption"] == "Insta only #coffee"
    assert saved[str(linkedin.id)]["caption"] == ""
    # The editor reads it from the page; without this a save would erase it.
    assert "Insta only #coffee" in response.content.decode()
    assert 'id="composer-overrides"' in response.content.decode()


@pytest.mark.django_db
def test_a_new_post_has_no_saved_captions(owner_client, workspace, instagram):
    assert owner_client.get(_new_url(workspace)).context["existing_overrides"] == {}


@pytest.mark.django_db
def test_the_form_still_posts_the_field_names_the_server_reads(owner_client, workspace, instagram):
    html = owner_client.get(_new_url(workspace)).content.decode()
    # Server side: request.POST["override_caption_<account>"] / ["override_title_<account>"].
    assert "'override_caption_' + accId" in html
    assert "'override_title_' + accId" in html
    assert 'name="caption"' in html
    assert 'name="selected_accounts"' in html


@pytest.mark.django_db
def test_header_has_the_title_status_and_the_actions(owner_client, workspace, user, instagram):
    html = owner_client.get(_new_url(workspace)).content.decode()
    assert "New post" in html and 'class="comp-status"' in html
    # The publish controls and the autosave indicator moved up but kept their ids.
    for hook in ('id="publish-mode-btn"', 'id="publish-action-btn"', 'id="publish-popover"', 'id="autosave-status"'):
        assert hook in html
    assert 'name="action" value="save_draft"' in html
    # They live inside the form, so submitting sends the chosen action.
    form_start = html.index('<form id="composer-form"')
    form_end = html.index("</form>", form_start)
    assert 'id="publish-action-btn"' in html[form_start:form_end]


@pytest.mark.django_db
def test_the_status_chip_shows_the_posts_status(owner_client, workspace, user, instagram):
    post = _draft(workspace, user, instagram)
    html = owner_client.get(_edit_url(workspace, post)).content.decode()
    assert "Edit post" in html
    assert 'class="comp-status">Draft<' in html


@pytest.mark.django_db
def test_channels_are_avatars_with_a_name_and_platform_on_hover(owner_client, workspace, instagram, linkedin):
    html = owner_client.get(_new_url(workspace)).content.decode()
    assert html.count('class="comp-av"') == 2
    assert 'title="Sky · Instagram"' in html
    assert "Select all" in html


@pytest.mark.django_db
def test_no_connected_channel_says_where_to_connect_one(owner_client, workspace):
    html = owner_client.get(_new_url(workspace)).content.decode()
    assert "No channels are connected yet." in html
    assert reverse("social_accounts:list", kwargs={"workspace_id": workspace.id}) in html


@pytest.mark.django_db
def test_details_are_one_compact_section(owner_client, workspace, instagram):
    html = owner_client.get(_new_url(workspace)).content.decode()
    assert 'aria-labelledby="composer-details"' in html
    assert 'name="internal_notes"' in html
    assert 'name="category"' not in html or "Details" in html
