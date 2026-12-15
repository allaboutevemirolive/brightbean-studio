"""Analytics page views.

A single workspace-scoped page that picks one connected social account at a
time and renders the design's Classic layout. HTMX partials handle range
toggles, sort/filter/page changes on the All-posts table, and the
post-detail drawer fetch.
"""

from __future__ import annotations

import contextlib
import json
import logging
import uuid
from datetime import date, timedelta
from urllib.parse import urlencode

from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.http import Http404, HttpRequest, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_GET

from apps.composer.models import PlatformPost
from apps.members.decorators import require_permission
from apps.members.models import WorkspaceMembership
from apps.social_accounts.models import AnalyticsPlatformConfig, SocialAccount
from apps.workspaces.models import Workspace

from . import compare, services
from .metrics import PLATFORM_COLOR, PLATFORM_PRIMARY

logger = logging.getLogger(__name__)

RANGE_CHOICES = (7, 30, 90)
DEFAULT_RANGE = 30


@login_required
@require_permission("view_analytics")
@require_GET
def analytics_status(request, workspace_id, account_id):
    workspace = _get_workspace(request, workspace_id)
    account = get_object_or_404(SocialAccount, pk=account_id, workspace=workspace, platform="instagram")
    return render(request, "analytics/_instagram_status.html", {"account": account, "workspace_id": workspace.id})


def _get_workspace(request, workspace_id):
    workspace = get_object_or_404(Workspace, id=workspace_id)
    if not WorkspaceMembership.objects.filter(user=request.user, workspace=workspace).exists():
        raise PermissionDenied("You are not a member of this workspace.")
    return workspace


def _analytics_accounts(workspace, enabled_platforms):
    """Every connected account in the workspace, annotated with why (if at all)
    analytics is unavailable for it.

    Deliberately unfiltered by platform: an account whose platform is switched
    off in ``AnalyticsPlatformConfig`` used to be dropped here, so it vanished
    from the account switcher with nothing anywhere saying why. It stays in the
    list now and carries its verdict, which the switcher and the page body both
    render.
    """
    accounts = list(
        SocialAccount.objects.filter(
            workspace=workspace,
            connection_status=SocialAccount.ConnectionStatus.CONNECTED,
        ).order_by("platform", "account_name")
    )
    for account in accounts:
        verdict = services.analytics_availability(account.platform, enabled_platforms)
        account.analytics_verdict = verdict
        account.analytics_unavailable_reason = verdict.message if verdict else None
    return accounts


def _preferred_account(accounts):
    """The account to land on: the first with working analytics, else the first.

    Shared by the index redirect and the unknown-``account_id`` fallback so the
    two ways of arriving without a specific account agree. Falling back to
    ``accounts[0]`` rather than the no-accounts page means a workspace whose
    only account is unavailable still gets the page explaining why.
    """
    return next((a for a in accounts if a.analytics_verdict is None), accounts[0])


def _parse_range(value: str | None) -> int:
    try:
        n = int(value or DEFAULT_RANGE)
    except (TypeError, ValueError):
        return DEFAULT_RANGE
    return n if n in RANGE_CHOICES else DEFAULT_RANGE


def _parse_days_filter(value: str | None) -> int | None:
    """Parse the All-posts table's date filter: 7|30|90 or "all"."""
    if value is None or value in ("", "all"):
        return None
    try:
        n = int(value)
    except (TypeError, ValueError):
        return None
    return n if n in RANGE_CHOICES else None


def _parse_page(value: str | None) -> int:
    """Coerce ``?page=`` into a positive int, defaulting to 1 on bad input.

    Without this, a request like ``?page=abc`` raises ValueError and 500s
    before ``all_posts_for()`` can clamp it.
    """
    try:
        n = int(value or "1")
    except (TypeError, ValueError):
        return 1
    return max(1, n)


@login_required
@require_permission("view_analytics")
def analytics_index(request: HttpRequest, workspace_id) -> HttpResponse:
    """Landing route: redirects to the first connected account with analytics."""
    workspace = _get_workspace(request, workspace_id)
    enabled = AnalyticsPlatformConfig.enabled_platforms()
    if not enabled:
        raise Http404("Analytics is disabled.")
    accounts = _analytics_accounts(workspace, enabled)
    if not accounts:
        return render(
            request,
            "analytics/no_accounts.html",
            {"workspace": workspace},
        )
    from django.urls import reverse

    target = _preferred_account(accounts)

    url = reverse("analytics:account", kwargs={"workspace_id": workspace.id, "account_id": target.id})
    # Keep what the link asked for (range, which Posts view), e.g. from the old Compare URL.
    return redirect(f"{url}?{request.GET.urlencode()}" if request.GET else url)


def _parse_date(value: str | None, default: date) -> date:
    try:
        return date.fromisoformat(value or "")
    except ValueError:
        return default


def _comparison_query(request: HttpRequest) -> dict:
    """The filters shared by the comparison page and the export."""
    today = timezone.localdate()
    accounts = []
    for raw in request.GET.getlist("account"):
        with contextlib.suppress(ValueError):
            accounts.append(str(uuid.UUID(raw)))
    at = request.GET.get("at", "")
    return {
        "since": _parse_date(request.GET.get("since"), today - timedelta(days=13)),
        "until": _parse_date(request.GET.get("until"), today),
        "accounts": accounts,
        "tags": request.GET.getlist("tag"),
        "by": "tag" if request.GET.get("by") == "tag" else "day",
        "at": int(at) if at in ("24", "48") else None,
        # On unless the submitted form had the box unticked.
        "exclude_own": "own" in request.GET if "since" in request.GET else True,
    }


def _comparison_rows(workspace, query: dict) -> list[dict]:
    posts = compare.published_posts(
        workspace, since=query["since"], until=query["until"], account_ids=query["accounts"]
    )
    return compare.post_rows(workspace, posts, exclude_own=query["exclude_own"], at_hours=query["at"])


# What the grouped Posts views can chart, in the order of the picker.
COMPARE_METRICS = (
    ("views", "Views"),
    ("views_per_post", "Views per post"),
    ("replies", "Replies"),
    ("replies_per_1000", "Replies per 1,000 views"),
    ("likes_per_1000", "Likes per 1,000 views"),
)
POSTS_VIEWS = (("posts", "Each post"), ("day", "By day"), ("tag", "By tag"))


def _decorate_groups(groups: list[dict], metric: str) -> list[dict]:
    """Bar sizes and the best group, for the chart and the table's data bars."""
    peak = max((g.get(metric) or 0 for g in groups), default=0)
    top_views = max((g["views"] for g in groups), default=0)
    step = max(1, -(-len(groups) // 10))  # label about ten bars, however many there are
    best = next((i for i, g in enumerate(groups) if peak and (g.get(metric) or 0) == peak), None)
    for i, group in enumerate(groups):
        value = group.get(metric)
        group["chart_value"] = value
        group["chart_pct"] = round((value or 0) / peak * 100) if peak else 0
        group["views_pct"] = round(group["views"] / top_views * 100) if top_views else 0
        group["is_best"] = best == i and len(groups) > 1
        group["show_label"] = i % step == 0
    return groups


def _grouped_posts_context(workspace, account, request: HttpRequest, days: int, by: str) -> dict:
    """The By day / By tag views of the Posts card, for the page's own date range."""
    scope = "all" if request.GET.get("scope") == "all" else "channel"
    metric = request.GET.get("compare_metric")
    metric = metric if metric in dict(COMPARE_METRICS) else "views"
    today = timezone.localdate()
    posts = compare.published_posts(
        workspace,
        since=today - timedelta(days=days - 1),
        until=today,
        account_ids=[account.id] if scope == "channel" else (),
    )
    rows = compare.post_rows(workspace, posts, exclude_own=True)
    groups = _decorate_groups(compare.group_rows(rows, by=by), metric)
    summary = compare.summarize(rows, by=by)
    return {
        "scope": scope,
        "compare_metric": metric,
        "metric_label": dict(COMPARE_METRICS)[metric],
        "metric_choices": COMPARE_METRICS,
        "groups": groups,
        "post_count": len(rows),
        # Posts exist but none has figures yet: say so once, not as rows of zeros.
        "no_figures": bool(summary["posts"]) and summary["without_data"] == summary["posts"],
    }


@login_required
@require_permission("view_analytics")
@require_GET
def compare_posts(request: HttpRequest, workspace_id) -> HttpResponse:
    """Compare lives in the Analytics page now (Posts > By day / By tag); old links land there."""
    from django.urls import reverse

    view = "tag" if request.GET.get("by") == "tag" else "day"
    return redirect(f"{reverse('analytics:index', kwargs={'workspace_id': workspace_id})}?posts_view={view}")


@login_required
@require_permission("view_analytics")
@require_GET
def export_csv(request: HttpRequest, workspace_id) -> HttpResponse:
    """Per-post figures (or their first hours, ``?data=hourly``) as CSV."""
    workspace = _get_workspace(request, workspace_id)
    query = _comparison_query(request)
    rows = _comparison_rows(workspace, query)
    if query["tags"]:
        rows = [row for row in rows if set(query["tags"]) & set(row["tags"])]

    hourly = request.GET.get("data") == "hourly"
    response = HttpResponse(content_type="text/csv; charset=utf-8")
    name = f"posts{'-hourly' if hourly else ''}-{query['since']}-to-{query['until']}.csv"
    response["Content-Disposition"] = f'attachment; filename="{name}"'
    (compare.write_hourly_csv if hourly else compare.write_posts_csv)(response, rows)
    return response


@login_required
@require_permission("view_analytics")
def analytics_account(request: HttpRequest, workspace_id, account_id) -> HttpResponse:
    """Main analytics page for one connected SocialAccount."""
    workspace = _get_workspace(request, workspace_id)
    enabled = AnalyticsPlatformConfig.enabled_platforms()
    if not enabled:
        raise Http404("Analytics is disabled.")

    accounts = _analytics_accounts(workspace, enabled)
    if not accounts:
        return render(request, "analytics/no_accounts.html", {"workspace": workspace})

    account = next((a for a in accounts if str(a.id) == str(account_id)), None)
    if account is None:
        return redirect("analytics:account", workspace_id=workspace.id, account_id=_preferred_account(accounts).id)

    days = _parse_range(request.GET.get("range"))
    primary_color = "var(--primary)"  # locked in chat — design's locked accent
    today = timezone.localdate()
    export_query = urlencode(
        {"account": account.id, "since": (today - timedelta(days=days - 1)).isoformat(), "until": today.isoformat()}
    )
    # Grouped views (By day / By tag) calculate rates YouTube's terms don't allow.
    can_group = account.platform != "youtube"
    posts_view = request.GET.get("posts_view", "posts")
    if posts_view not in ("day", "tag") or not can_group:
        posts_view = "posts"

    has_any_post = PlatformPost.objects.filter(
        social_account=account,
        status=PlatformPost.Status.PUBLISHED,
    ).exists()

    # Empty / "freshly connected" state: no published posts AND no snapshot rows.
    from .models import AccountInsightsSnapshot

    has_snapshots = AccountInsightsSnapshot.objects.filter(social_account=account).exists()
    youtube_bundle = services.account_analytics_bundle(account, days) if account.platform == "youtube" else None
    if youtube_bundle is not None:
        has_snapshots = has_snapshots or bool(youtube_bundle["native_current"])
    is_fresh = not has_any_post and not has_snapshots
    # Every gate comes from the one shared predicate, which also reports which
    # of them fired — only the admin-disabled one has a fix to offer (enable,
    # then reconnect), so the template needs the cause, not just the message.
    verdict = account.analytics_verdict
    analytics_unavailable = verdict is not None

    context: dict = {
        "workspace": workspace,
        "active_account": account,
        "accounts": accounts,
        "days": days,
        "range_choices": RANGE_CHOICES,
        "primary_color": primary_color,
        "platform_color": PLATFORM_COLOR.get(account.platform, "var(--primary)"),
        # Copy for the "calculated by BrightBean" labels on derived metrics.
        "platform_name": services.platform_name(account),
        "content_noun": services.content_noun(account),
        "is_fresh": is_fresh,
        "reporting_period": youtube_bundle["reporting_period"] if youtube_bundle is not None else None,
        # An unavailable platform gets its own reconnect instructions inside
        # the empty state, so suppressing the scope banner here keeps one set
        # of instructions on screen instead of two competing ones.
        "analytics_needs_reconnect": account.analytics_needs_reconnect and not analytics_unavailable,
        "analytics_unavailable": analytics_unavailable,
        "analytics_unavailable_notice": verdict.message if verdict else "",
        "analytics_disabled_by_admin": bool(verdict and verdict.cause == services.CAUSE_DISABLED),
        "export_query": export_query,
        "can_group": can_group,
        "posts_view": posts_view,
        "posts_views": POSTS_VIEWS if can_group else POSTS_VIEWS[:1],
        "scope": "channel",
        "posts_query": "",
    }

    if analytics_unavailable:
        table = services.all_posts_for(
            account,
            days_filter=_parse_days_filter(request.GET.get("table_range")),
            sort_key="date",
            sort_dir=request.GET.get("dir", "desc"),
            type_filter=request.GET.get("type", "all"),
            page=_parse_page(request.GET.get("page")),
        )
        # Strip metric columns — they'd all be 0 and contradict the
        # "analytics aren't available" notice above the table.
        table["metric_labels"] = []
        context["table"] = table
        if request.headers.get("HX-Request") and request.GET.get("partial") == "table":
            return render(request, "analytics/_post_table.html", context)
        if request.headers.get("HX-Request") and request.GET.get("partial") == "page":
            return render(request, "analytics/_page.html", context)
        return render(request, "analytics/index.html", context)

    if is_fresh:
        if request.headers.get("HX-Request") and request.GET.get("partial") == "page":
            return render(request, "analytics/_page.html", context)
        return render(request, "analytics/index.html", context)

    # Compute the bundle once and thread it into every consumer — the
    # post-level fallback inside the bundle is the dominant cost, and calling
    # these helpers without ``bundle`` re-runs it 3-4 times per render.
    bundle = youtube_bundle if youtube_bundle is not None else services.account_analytics_bundle(account, days)
    follower_g = services.follower_growth(account, days, bundle=bundle)
    hero_cards = services.hero_cards(account, days, bundle=bundle)
    engagement = services.engagement_card(account, days, bundle=bundle)
    chart = services.hero_chart_data(
        account,
        days,
        metric=request.GET.get("chart_metric"),
        bundle=bundle,
    )
    table = None
    grouped: dict = {}
    if posts_view == "posts":
        table = services.all_posts_for(
            account,
            # One range for the whole page: the table follows the page, not a filter of its own.
            days_filter=days,
            sort_key=request.GET.get("sort") or PLATFORM_PRIMARY.get(account.platform),
            sort_dir=request.GET.get("dir", "desc"),
            type_filter=request.GET.get("type", "all"),
            page=_parse_page(request.GET.get("page")),
        )
    else:
        grouped = _grouped_posts_context(workspace, account, request, days, posts_view)

    # Interactions: the engagement numerator, as one headline number.
    interactions = None
    if engagement and engagement["parts"]:
        parts = [p for p in engagement["parts"] if p["derived"].available]
        interactions = {
            "total": sum(p["derived"].value for p in parts),
            "parts": parts[:2],
        }

    context.update(
        {
            "interactions": interactions,
            "chart_metric_keys": [chip["key"] for chip in chart["chips"]],
            "follower_growth": follower_g,
            "hero_cards": hero_cards,
            "engagement": engagement,
            "calculated_note": services.calculated_metrics_note(
                account, cards=hero_cards, engagement=engagement, chart=chart, growth=follower_g
            ),
            "chart": chart,
            "reporting_period": bundle.get("reporting_period"),
            # ``null`` for days not reported yet: Chart.js draws those as a gap.
            "chart_series_json": json.dumps([None if v is None else round(v, 4) for v in chart["derived"].series]),
            "chart_labels_json": json.dumps(chart["labels"]),
            "chart_previous_json": json.dumps([None if v is None else round(v, 4) for v in chart["previous"]]),
            "table": table,
            **grouped,
            # Carried by the range links so changing the range keeps the Posts view.
            "posts_query": (
                f"&posts_view={posts_view}{'&scope=all' if grouped.get('scope') == 'all' else ''}"
                f"&compare_metric={grouped['compare_metric']}"
                if grouped
                else ""
            ),
        }
    )

    if request.headers.get("HX-Request") and request.GET.get("partial") == "posts":
        return render(request, "analytics/_posts_card.html", context)

    if request.headers.get("HX-Request") and request.GET.get("partial") == "chart":
        return render(request, "analytics/_hero_chart.html", context)
    if request.headers.get("HX-Request") and request.GET.get("partial") == "table":
        return render(request, "analytics/_post_table.html", context)
    if request.headers.get("HX-Request") and request.GET.get("partial") == "page":
        # Full-page swap when account switcher is clicked via HTMX
        return render(request, "analytics/_page.html", context)

    return render(request, "analytics/index.html", context)


@login_required
@require_permission("view_analytics")
def post_detail(request: HttpRequest, workspace_id, post_id) -> HttpResponse:
    """HTMX-loaded payload for the slide-over post-detail drawer."""
    workspace = _get_workspace(request, workspace_id)
    post = get_object_or_404(
        PlatformPost.objects.select_related("social_account", "post").prefetch_related(
            "post__media_attachments__media_asset"
        ),
        id=post_id,
        social_account__workspace=workspace,
    )
    context = services.post_detail(post)
    context.update({"workspace": workspace})
    return render(request, "analytics/_post_detail.html", context)
