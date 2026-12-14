"""Reconnecting under a new app must not strand the history on a second account."""

from datetime import timedelta

import pytest
from django.urls import reverse
from django.utils import timezone

from apps.analytics.models import AccountInsightsSnapshot
from apps.calendar.models import PostingSlot
from apps.composer.models import PlatformPost, Post
from apps.members.models import OrgMembership, WorkspaceMembership
from apps.social_accounts.merge import MergeError, mark_duplicates, merge_accounts
from apps.social_accounts.models import SocialAccount
from apps.workspaces.models import Workspace


@pytest.fixture
def workspace(db, organization):
    return Workspace.objects.create(name="Merge WS", organization=organization)


def _account(workspace, platform_id, *, handle="brand", days_ago=0, token="token"):
    account = SocialAccount.objects.create(
        workspace=workspace,
        platform="threads",
        account_platform_id=platform_id,
        account_name="Brand",
        account_handle=handle,
        oauth_access_token=token,
        connection_status="connected",
    )
    SocialAccount.objects.filter(pk=account.pk).update(connected_at=timezone.now() - timedelta(days=days_ago))
    account.refresh_from_db()
    return account


def _row(workspace, account, status="published", post=None):
    post = post or Post.objects.create(workspace=workspace, caption="hi")
    return PlatformPost.objects.create(post=post, social_account=account, status=status)


@pytest.mark.django_db
def test_only_the_newer_copy_is_flagged(workspace):
    old = _account(workspace, "old", days_ago=30)
    new = _account(workspace, "new", handle="@Brand")
    other = _account(workspace, "x", handle="someoneelse")

    flags = {a.pk: a.duplicate_of for a in mark_duplicates([new, old, other])}

    assert flags == {new.pk: old, old.pk: None, other.pk: None}


@pytest.mark.django_db
def test_merge_keeps_history_and_takes_the_new_connection(workspace):
    old = _account(workspace, "old", days_ago=30, token="dead")
    new = _account(workspace, "new", token="fresh")
    history = _row(workspace, old)
    since_reconnect = _row(workspace, new)
    PostingSlot.objects.create(social_account=new, day_of_week=1, time="09:00")
    today = timezone.localdate()
    AccountInsightsSnapshot.objects.create(social_account=old, metric_key="followers", date=today, value=1)
    AccountInsightsSnapshot.objects.create(social_account=new, metric_key="followers", date=today, value=2)

    kept = merge_accounts(old, new)

    assert kept.pk == old.pk
    assert (kept.account_platform_id, kept.oauth_access_token) == ("new", "fresh")
    assert not SocialAccount.objects.filter(pk=new.pk).exists()
    rows = set(PlatformPost.objects.filter(social_account=kept).values_list("pk", flat=True))
    assert rows == {history.pk, since_reconnect.pk}
    assert PostingSlot.objects.filter(social_account=kept).count() == 1
    assert AccountInsightsSnapshot.objects.filter(social_account=kept).count() == 1


@pytest.mark.django_db
def test_a_post_on_both_keeps_the_published_row(workspace):
    old = _account(workspace, "old", days_ago=30)
    new = _account(workspace, "new")
    post = Post.objects.create(workspace=workspace, caption="both")
    sent = _row(workspace, old, post=post)
    _row(workspace, new, status="draft", post=post)

    merge_accounts(old, new)

    assert list(PlatformPost.objects.filter(post=post).values_list("pk", flat=True)) == [sent.pk]


@pytest.mark.django_db
def test_published_to_both_is_refused_and_nothing_changes(workspace):
    old = _account(workspace, "old", days_ago=30)
    new = _account(workspace, "new")
    post = Post.objects.create(workspace=workspace, caption="both")
    _row(workspace, old, post=post)
    _row(workspace, new, post=post)

    with pytest.raises(MergeError):
        merge_accounts(old, new)

    assert PlatformPost.objects.filter(post=post).count() == 2


@pytest.mark.django_db
def test_the_accounts_page_offers_the_merge(client, user, organization, workspace):
    OrgMembership.objects.filter(user=user).delete()
    OrgMembership.objects.create(user=user, organization=organization, org_role="owner")
    WorkspaceMembership.objects.create(user=user, workspace=workspace, workspace_role="owner")
    old = _account(workspace, "old", days_ago=30)
    new = _account(workspace, "new")
    client.force_login(user)

    page = client.get(reverse("social_accounts:list", args=[workspace.id]))
    assert "Is this the same account?" in page.content.decode()

    client.post(reverse("social_accounts:merge", args=[workspace.id, new.id]), {"keep_id": old.id})
    assert list(SocialAccount.objects.values_list("pk", flat=True)) == [old.pk]
