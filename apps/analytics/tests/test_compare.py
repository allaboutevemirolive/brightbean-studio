"""The 12-against-13-December comparison, without scripts or a spreadsheet."""

import csv
import io
from datetime import UTC, datetime, timedelta

import pytest
from django.urls import reverse
from django.utils import timezone

from apps.analytics.compare import group_rows, post_rows, published_posts
from apps.analytics.models import PostInsightsHourly, PostInsightsSnapshot
from apps.analytics.tasks import _write_post_snapshot
from apps.composer.models import PlatformPost, Post
from apps.members.models import OrgMembership, WorkspaceMembership
from apps.social_accounts.models import SocialAccount
from apps.workspaces.models import Workspace
from providers.threads import ThreadsProvider


@pytest.fixture
def workspace(db, organization):
    organization.default_timezone = "Asia/Kuala_Lumpur"
    organization.save()
    return Workspace.objects.create(organization=organization, name="ws")


@pytest.fixture
def account(workspace):
    return SocialAccount.objects.create(
        workspace=workspace,
        platform="threads",
        account_platform_id="1",
        account_name="Brand",
        connection_status="connected",
    )


def _sent(workspace, account, when, *, caption="hi", tags=(), views=0, replies=0, own=0, **extra):
    post = Post.objects.create(workspace=workspace, caption=caption, tags=list(tags))
    row = PlatformPost.objects.create(post=post, social_account=account, status="published", published_at=when, **extra)
    for key, value in (("views", views), ("replies", replies), ("own_replies", own)):
        if value:
            PostInsightsSnapshot.objects.create(platform_post=row, metric_key=key, date=when.date(), value=value)
    return row


TWELFTH = datetime(2026, 12, 12, 2, 0, tzinfo=UTC)
# 17:00 UTC on the 12th is 01:00 on the 13th in Kuala Lumpur.
THIRTEENTH = datetime(2026, 12, 12, 17, 0, tzinfo=UTC)


def _rows(workspace, **kwargs):
    posts = published_posts(workspace, since=TWELFTH.date(), until=TWELFTH.date() + timedelta(days=2))
    return post_rows(workspace, posts, **kwargs)


@pytest.mark.django_db
def test_two_days_side_by_side_without_our_own_replies(workspace, account):
    _sent(workspace, account, TWELFTH, views=1000, replies=12, own=2)
    _sent(workspace, account, TWELFTH, views=1000, replies=1, first_comment_status="posted")
    _sent(workspace, account, THIRTEENTH, views=500, replies=10)

    by_day = group_rows(_rows(workspace), by="day")

    assert [(g["name"].day, g["posts"], g["replies"], g["replies_per_1000"]) for g in by_day] == [
        (12, 2, 10, 5.0),
        (13, 1, 10, 20.0),
    ]
    assert group_rows(_rows(workspace, exclude_own=False), by="day")[0]["replies"] == 13


@pytest.mark.django_db
def test_grouping_by_tag(workspace, account):
    _sent(workspace, account, TWELFTH, tags=["hook"], views=100, replies=4)
    _sent(workspace, account, TWELFTH, tags=["plain", "hook"], views=100, replies=2)

    groups = group_rows(_rows(workspace), by="tag")

    assert [(g["name"], g["posts"], g["replies_per_1000"]) for g in groups] == [("hook", 2, 30.0), ("plain", 1, 20.0)]


@pytest.mark.django_db
def test_the_first_hours_are_kept(workspace, account):
    fresh = _sent(workspace, account, timezone.now() - timedelta(hours=3))
    old = _sent(workspace, account, timezone.now() - timedelta(days=5))

    for row in (fresh, old):
        _write_post_snapshot(row, {"views": 70}, timezone.now().date())

    assert list(PostInsightsHourly.objects.values_list("platform_post", "hour", "value")) == [(fresh.pk, 3, 70.0)]


def test_threads_counts_the_accounts_own_replies():
    provider = ThreadsProvider({})

    def fake(method, url, **kwargs):
        import httpx

        if url.endswith("/replies"):
            return httpx.Response(200, json={"data": [{"is_reply_owned_by_me": True}, {"is_reply_owned_by_me": False}]})
        return httpx.Response(200, json={"data": [{"name": "replies", "values": [{"value": 2}]}]})

    provider._request = fake

    assert provider.get_post_metrics("t", "1").extra["own_replies"] == 1


@pytest.mark.django_db
def test_the_page_and_the_export(client, user, organization, workspace, account):
    OrgMembership.objects.filter(user=user).delete()
    OrgMembership.objects.create(user=user, organization=organization, org_role="owner")
    WorkspaceMembership.objects.create(user=user, workspace=workspace, workspace_role="owner")
    _sent(workspace, account, TWELFTH, caption="=cmd()", views=200, replies=3)
    client.force_login(user)
    query = {"since": "2026-12-12", "until": "2026-12-13", "own": "1", "by": "day"}

    # Compare moved into the Analytics page (Posts > By day); the old address lands there.
    page = client.get(reverse("analytics:compare", args=[workspace.id]), query)
    assert page.status_code == 302
    assert page["Location"] == reverse("analytics:index", args=[workspace.id]) + "?posts_view=day"

    export = client.get(reverse("analytics:export", args=[workspace.id]), query)
    (row,) = list(csv.DictReader(io.StringIO(export.content.decode())))
    assert row["published_at"] == "2026-12-12T10:00+08:00"
    # A caption must not run as a spreadsheet formula.
    assert row["caption"] == "'=cmd()"
    assert (row["views"], row["replies"], row["replies_per_1000_views"]) == ("200.0", "3.0", "15.0")
