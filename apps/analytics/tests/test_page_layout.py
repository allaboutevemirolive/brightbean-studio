"""The Analytics page layout: one KPI strip that picks the chart, one date range."""

from datetime import timedelta

import pytest
from django.urls import reverse
from django.utils import timezone

from apps.accounts.models import User
from apps.analytics.models import AccountInsightsSnapshot
from apps.composer.models import PlatformPost, Post
from apps.members.models import OrgMembership, WorkspaceMembership
from apps.organizations.models import Organization
from apps.social_accounts.models import SocialAccount
from apps.workspaces.models import Workspace


@pytest.fixture
def workspace(db):
    org = Organization.objects.create(name="Layout Org")
    return Workspace.objects.create(organization=org, name="Layout WS")


@pytest.fixture
def owner_client(client, workspace):
    user = User.objects.create_user(email="layout@example.com", password="testpass123", tos_accepted_at=timezone.now())
    OrgMembership.objects.create(user=user, organization=workspace.organization, org_role=OrgMembership.OrgRole.OWNER)
    WorkspaceMembership.objects.create(
        user=user, workspace=workspace, workspace_role=WorkspaceMembership.WorkspaceRole.OWNER
    )
    client.force_login(user)
    return client


@pytest.fixture
def instagram(workspace):
    account = SocialAccount.objects.create(
        workspace=workspace,
        platform="instagram",
        account_platform_id="ig-1",
        account_name="Sky",
        follower_count=1000,
        oauth_access_token="token",
        connection_status=SocialAccount.ConnectionStatus.CONNECTED,
    )
    today = timezone.now().date()
    for metric, value in (("reach", 400), ("views", 800), ("likes", 30), ("comments", 5), ("saves", 4), ("shares", 3)):
        for i in range(30):
            AccountInsightsSnapshot.objects.create(
                social_account=account, metric_key=metric, date=today - timedelta(days=i), value=value
            )
    return account


def _url(workspace, account):
    return reverse("analytics:account", kwargs={"workspace_id": workspace.id, "account_id": account.id})


@pytest.mark.django_db
def test_one_strip_replaces_the_hero_cards_and_chart_chips(owner_client, workspace, instagram):
    html = owner_client.get(_url(workspace, instagram)).content.decode()
    assert 'class="a-strip"' in html
    for label in ("Followers", "Reach", "Views", "Engagement rate", "Interactions"):
        assert label in html
    assert "a-hero-row" not in html
    # The chart's own menu lists every chartable metric.
    assert 'aria-label="Metric shown in the chart"' in html


@pytest.mark.django_db
def test_calculated_labels_stay_visible(owner_client, workspace, instagram):
    html = owner_client.get(_url(workspace, instagram)).content.decode()
    assert "Calculated by BrightBean" in html
    assert "calculated by BrightBean, not reported by Instagram" in html


@pytest.mark.django_db
def test_chart_metric_buttons_in_the_strip_load_the_chart_partial(owner_client, workspace, instagram):
    html = owner_client.get(_url(workspace, instagram)).content.decode()
    assert "chart_metric=views&partial=chart" in html


@pytest.mark.django_db
def test_chart_partial_returns_the_chosen_metric_with_a_previous_period(owner_client, workspace, instagram):
    response = owner_client.get(
        _url(workspace, instagram), {"range": "7", "chart_metric": "likes", "partial": "chart"}, HTTP_HX_REQUEST="true"
    )
    chart = response.context["chart"]
    assert chart["metric"] == "likes"
    assert len(chart["previous"]) == 7
    assert 'data-previous="[' in response.content.decode()
    assert '<option value="likes" selected>' in response.content.decode()


@pytest.mark.django_db
def test_the_posts_table_follows_the_page_range(owner_client, workspace, instagram):
    now = timezone.now()
    for days_ago, caption in ((3, "Recent"), (20, "Older")):
        post = Post.objects.create(workspace=workspace, author=User.objects.first(), caption=caption)
        PlatformPost.objects.create(
            post=post,
            social_account=instagram,
            status=PlatformPost.Status.PUBLISHED,
            published_at=now - timedelta(days=days_ago),
            scheduled_at=now - timedelta(days=days_ago),
        )
    seven = owner_client.get(_url(workspace, instagram), {"range": "7"})
    thirty = owner_client.get(_url(workspace, instagram), {"range": "30"})
    assert seven.context["table"]["days_filter"] == 7
    assert [r["caption"] for r in seven.context["table"]["rows"]] == ["Recent"]
    assert {r["caption"] for r in thirty.context["table"]["rows"]} == {"Recent", "Older"}
    assert "table_range" not in seven.content.decode()


@pytest.mark.django_db
def test_posts_without_metrics_say_so(owner_client, workspace, instagram):
    post = Post.objects.create(workspace=workspace, author=User.objects.first(), caption="Fresh")
    PlatformPost.objects.create(
        post=post,
        social_account=instagram,
        status=PlatformPost.Status.PUBLISHED,
        published_at=timezone.now() - timedelta(days=1),
        scheduled_at=timezone.now() - timedelta(days=1),
    )
    html = owner_client.get(_url(workspace, instagram)).content.decode()
    assert "Metrics not synced yet" in html


@pytest.mark.django_db
def test_interactions_adds_up_the_engagement_parts(owner_client, workspace, instagram):
    interactions = owner_client.get(_url(workspace, instagram), {"range": "7"}).context["interactions"]
    assert interactions["total"] == pytest.approx(7 * (30 + 5 + 4 + 3))
    assert len(interactions["parts"]) == 2


@pytest.mark.django_db
def test_the_range_links_carry_the_chart_metric(owner_client, workspace, instagram):
    html = owner_client.get(_url(workspace, instagram), {"chart_metric": "views"}).content.decode()
    assert "?range=7&chart_metric=views" in html
