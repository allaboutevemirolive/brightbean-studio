"""Posts > By day / By tag on the Analytics page (what used to be the Compare page)."""

from datetime import timedelta

import pytest
from django.urls import reverse
from django.utils import timezone

from apps.accounts.models import User
from apps.analytics.models import PostInsightsSnapshot
from apps.composer.models import PlatformPost, Post
from apps.members.models import OrgMembership, WorkspaceMembership
from apps.organizations.models import Organization
from apps.social_accounts.models import SocialAccount
from apps.workspaces.models import Workspace


@pytest.fixture
def workspace(db):
    org = Organization.objects.create(name="Compare Org")
    return Workspace.objects.create(organization=org, name="Compare WS", timezone="UTC")


@pytest.fixture
def user(workspace):
    user = User.objects.create_user(email="cmp@example.com", password="testpass123", tos_accepted_at=timezone.now())
    OrgMembership.objects.create(user=user, organization=workspace.organization, org_role=OrgMembership.OrgRole.OWNER)
    WorkspaceMembership.objects.create(
        user=user, workspace=workspace, workspace_role=WorkspaceMembership.WorkspaceRole.OWNER
    )
    return user


@pytest.fixture
def owner_client(client, user):
    client.force_login(user)
    return client


def _account(workspace, platform="instagram", name="Sky"):
    return SocialAccount.objects.create(
        workspace=workspace,
        platform=platform,
        account_platform_id=f"{platform}-{name}",
        account_name=name,
        oauth_access_token="token",
        connection_status=SocialAccount.ConnectionStatus.CONNECTED,
    )


@pytest.fixture
def account(workspace):
    return _account(workspace)


def _post(workspace, user, account, *, days_ago, views=None, tags=(), likes=0, replies=0):
    when = timezone.now() - timedelta(days=days_ago)
    post = Post.objects.create(workspace=workspace, author=user, caption="Hi", tags=list(tags))
    pp = PlatformPost.objects.create(
        post=post, social_account=account, status=PlatformPost.Status.PUBLISHED, published_at=when, scheduled_at=when
    )
    if views is not None:
        for key, value in (("views", views), ("likes", likes), ("replies", replies)):
            PostInsightsSnapshot.objects.create(platform_post=pp, metric_key=key, date=when.date(), value=value)
    return pp


def _url(workspace, account):
    return reverse("analytics:account", kwargs={"workspace_id": workspace.id, "account_id": account.id})


def _get(client, workspace, account, **params):
    return client.get(_url(workspace, account), params)


@pytest.mark.django_db
def test_each_post_is_still_the_default_view(owner_client, workspace, user, account):
    _post(workspace, user, account, days_ago=1, views=10)
    page = _get(owner_client, workspace, account)
    assert page.context["posts_view"] == "posts"
    assert page.context["table"] is not None
    html = page.content.decode()
    assert 'id="analytics-posts-card"' in html
    for label in ("Each post", "By day", "By tag"):
        assert label in html


@pytest.mark.django_db
def test_by_day_groups_this_channels_posts_for_the_page_range(owner_client, workspace, user, account):
    other = _account(workspace, name="Other")
    _post(workspace, user, account, days_ago=1, views=900)
    _post(workspace, user, account, days_ago=20, views=100)
    _post(workspace, user, other, days_ago=1, views=5000)
    seven = _get(owner_client, workspace, account, posts_view="day", range="7").context
    assert seven["table"] is None
    assert [g["views"] for g in seven["groups"]] == [900]
    thirty = _get(owner_client, workspace, account, posts_view="day", range="30").context
    assert sorted(g["views"] for g in thirty["groups"]) == [100, 900]


@pytest.mark.django_db
def test_all_channels_widens_the_scope(owner_client, workspace, user, account):
    other = _account(workspace, name="Other")
    _post(workspace, user, account, days_ago=1, views=900)
    _post(workspace, user, other, days_ago=1, views=5000)
    context = _get(owner_client, workspace, account, posts_view="day", scope="all").context
    assert context["scope"] == "all"
    assert context["groups"][0]["views"] == 5900


@pytest.mark.django_db
def test_totals_count_each_post_once_by_tag(owner_client, workspace, user, account):
    _post(workspace, user, account, days_ago=1, views=1000, tags=("a", "b"))
    _post(workspace, user, account, days_ago=2, views=500, tags=("a",))
    context = _get(owner_client, workspace, account, posts_view="tag").context
    assert context["post_count"] == 2
    assert {g["name"]: g["posts"] for g in context["groups"]} == {"a": 2, "b": 1}


@pytest.mark.django_db
def test_the_best_group_follows_the_chosen_metric(owner_client, workspace, user, account):
    _post(workspace, user, account, days_ago=1, views=900, likes=9, replies=1)
    _post(workspace, user, account, days_ago=2, views=100, likes=50, replies=40)
    views = _get(owner_client, workspace, account, posts_view="day", compare_metric="views").context["groups"]
    assert [g["views"] for g in views if g["is_best"]] == [900]
    replies = _get(owner_client, workspace, account, posts_view="day", compare_metric="replies_per_1000").context[
        "groups"
    ]
    assert [g["views"] for g in replies if g["is_best"]] == [100]


@pytest.mark.django_db
def test_unknown_view_and_metric_fall_back(owner_client, workspace, user, account):
    _post(workspace, user, account, days_ago=1, views=10)
    assert _get(owner_client, workspace, account, posts_view="<script>").context["posts_view"] == "posts"
    context = _get(owner_client, workspace, account, posts_view="day", compare_metric="<script>").context
    assert context["compare_metric"] == "views"


@pytest.mark.django_db
def test_a_single_group_is_not_called_best_and_bars_scale_to_the_biggest(owner_client, workspace, user, account):
    _post(workspace, user, account, days_ago=1, views=10)
    groups = _get(owner_client, workspace, account, posts_view="day").context["groups"]
    assert len(groups) == 1 and not groups[0]["is_best"]
    _post(workspace, user, account, days_ago=2, views=2)
    pcts = sorted(g["chart_pct"] for g in _get(owner_client, workspace, account, posts_view="day").context["groups"])
    assert pcts == [20, 100]


@pytest.mark.django_db
def test_posts_without_figures_get_one_banner(owner_client, workspace, user, account):
    _post(workspace, user, account, days_ago=1)
    page = _get(owner_client, workspace, account, posts_view="day")
    assert page.context["no_figures"] is True
    assert "No figures yet." in page.content.decode()


@pytest.mark.django_db
def test_the_posts_card_alone_is_returned_for_htmx(owner_client, workspace, user, account):
    _post(workspace, user, account, days_ago=1, views=10)
    response = owner_client.get(
        _url(workspace, account), {"posts_view": "day", "partial": "posts"}, HTTP_HX_REQUEST="true"
    )
    html = response.content.decode()
    assert html.lstrip().startswith("{% load") is False
    assert 'id="analytics-posts-card"' in html
    assert "Key numbers" not in html


@pytest.mark.django_db
def test_the_range_links_keep_the_posts_view(owner_client, workspace, user, account):
    _post(workspace, user, account, days_ago=1, views=10)
    html = _get(
        owner_client, workspace, account, posts_view="tag", scope="all", compare_metric="replies"
    ).content.decode()
    assert "&amp;posts_view=tag&amp;scope=all&amp;compare_metric=replies" in html


@pytest.mark.django_db
def test_export_menu_follows_the_page_range(owner_client, workspace, user, account):
    _post(workspace, user, account, days_ago=1, views=10)
    page = _get(owner_client, workspace, account, range="7")
    query = page.context["export_query"]
    assert f"account={account.id}" in query
    since = (timezone.localdate() - timedelta(days=6)).isoformat()
    assert f"since={since}" in query
    html = page.content.decode()
    assert "First 48 hours of each post (CSV)" in html


@pytest.mark.django_db
def test_youtube_keeps_only_each_post_and_has_no_export(owner_client, workspace, user):
    channel = _account(workspace, platform="youtube", name="Channel")
    _post(workspace, user, channel, days_ago=1, views=10)
    page = _get(owner_client, workspace, channel, posts_view="day")
    assert page.status_code == 200
    assert page.context["can_group"] is False
    assert page.context["posts_view"] == "posts"
    html = page.content.decode()
    assert ">By day</a>" not in html
    assert "First 48 hours of each post" not in html


@pytest.mark.django_db
def test_the_old_compare_address_lands_in_analytics(owner_client, workspace, user, account):
    _post(workspace, user, account, days_ago=1, views=10)
    response = owner_client.get(reverse("analytics:compare", args=[workspace.id]), {"by": "tag"}, follow=True)
    assert response.redirect_chain[-1][0] == _url(workspace, account) + "?posts_view=tag"
    assert response.context["posts_view"] == "tag"


@pytest.mark.django_db
def test_many_days_label_about_ten_bars(owner_client, workspace, user, account):
    for day in range(1, 31):
        _post(workspace, user, account, days_ago=day, views=day)
    groups = _get(owner_client, workspace, account, posts_view="day", range="90").context["groups"]
    assert len(groups) == 30
    assert 8 <= sum(g["show_label"] for g in groups) <= 12
