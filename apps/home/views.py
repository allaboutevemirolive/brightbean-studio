"""Home: what needs attention, what is coming up, and the week at a glance.

Home links to the pages that do the work (Publish, Inbox, Channels); it never
duplicates them. Every number here comes from data those pages already own.
"""

import zoneinfo
from collections import defaultdict
from datetime import datetime, time, timedelta

from django.contrib.auth.decorators import login_required
from django.db.models import Count, Min, Q
from django.shortcuts import render
from django.urls import reverse
from django.utils import timezone
from django.utils.timesince import timesince

from apps.common.context_processors import FAILED_BADGE_DAYS
from apps.composer.models import PlatformPost, Post
from apps.inbox.models import InboxMessage
from apps.members.decorators import membership_permissions
from apps.social_accounts.models import SocialAccount

from .snapshot import SNAPSHOT_DAYS, channel_snapshot

UPCOMING_DAYS = 7
POSTS_SHOWN_PER_DAY = 2
CHANNEL_ROWS_SHOWN = 3
REVIEW_STATUSES = (PlatformPost.Status.PENDING_REVIEW, PlatformPost.Status.PENDING_CLIENT)
BROKEN_STATUSES = (
    SocialAccount.ConnectionStatus.DISCONNECTED,
    SocialAccount.ConnectionStatus.ERROR,
    SocialAccount.ConnectionStatus.TOKEN_EXPIRING,
)


def _display_zone(workspace):
    name = workspace.timezone or workspace.organization.default_timezone or "UTC"
    try:
        return zoneinfo.ZoneInfo(name)
    except (zoneinfo.ZoneInfoNotFoundError, ValueError):
        return zoneinfo.ZoneInfo("UTC")


def _greeting(user, hour):
    part = "morning" if hour < 12 else "afternoon" if hour < 18 else "evening"
    first = (user.name or "").split()[0] if getattr(user, "name", "") else user.email.split("@")[0]
    return f"Good {part}, {first}"


def _publish_url(workspace_id, **params):
    url = reverse("calendar:calendar", kwargs={"workspace_id": workspace_id})
    if params:
        url += "?" + "&".join(f"{key}={value}" for key, value in params.items())
    return url


def _attention_items(workspace, perms, now):
    """One row per thing that is wrong now, each with a single place to fix it."""
    items = []

    failed = PlatformPost.objects.filter(
        post__workspace_id=workspace.id,
        status=PlatformPost.Status.FAILED,
        updated_at__gte=now - timedelta(days=FAILED_BADGE_DAYS),
    )
    failed_count = failed.count()
    if failed_count:
        platforms = dict(SocialAccount._meta.get_field("platform").choices)
        names = sorted({platforms.get(p, p) for p in failed.values_list("social_account__platform", flat=True)})
        items.append(
            {
                "tone": "red",
                "icon": "x",
                "title": f"{failed_count} post{'s' if failed_count != 1 else ''} failed to publish",
                "detail": f"{', '.join(names[:3])} · last {FAILED_BADGE_DAYS} days",
                "action": "View",
                "url": _publish_url(workspace.id, mode="list", tab="sent"),
            }
        )

    if perms.get("approve_posts", False):
        waiting = PlatformPost.objects.filter(post__workspace_id=workspace.id, status__in=REVIEW_STATUSES)
        stats = waiting.aggregate(posts=Count("post_id", distinct=True), oldest=Min("updated_at"))
        if stats["posts"]:
            posts = stats["posts"]
            items.append(
                {
                    "tone": "amber",
                    "icon": "clock",
                    "title": f"{posts} post{'s' if posts != 1 else ''} waiting for your approval",
                    "detail": f"Oldest waiting {timesince(stats['oldest'], now)}",
                    "action": "Review",
                    "url": _publish_url(workspace.id, mode="list", tab="approvals"),
                }
            )

    if perms.get("manage_social_accounts", False):
        broken = list(
            SocialAccount.objects.for_workspace(workspace.id)
            .filter(connection_status__in=BROKEN_STATUSES, archived_at__isnull=True)
            .order_by("platform", "account_name")
        )
        channels_url = reverse("social_accounts:list", kwargs={"workspace_id": workspace.id})
        for account in broken[:CHANNEL_ROWS_SHOWN]:
            expiring = account.connection_status == SocialAccount.ConnectionStatus.TOKEN_EXPIRING
            items.append(
                {
                    "tone": "red",
                    "icon": "plug",
                    "title": f"{account.display_label}'s access is about to expire"
                    if expiring
                    else f"{account.display_label} needs reconnecting",
                    "detail": (account.last_error_reason or account.last_error or account.get_platform_display())[:90],
                    "action": "Fix",
                    "url": f"{channels_url}#account-{account.id}",
                }
            )
        if len(broken) > CHANNEL_ROWS_SHOWN:
            extra = len(broken) - CHANNEL_ROWS_SHOWN
            items.append(
                {
                    "tone": "red",
                    "icon": "plug",
                    "title": f"{extra} more channel{'s' if extra != 1 else ''} need attention",
                    "detail": "",
                    "action": "View",
                    "url": channels_url,
                }
            )

    unread = InboxMessage.objects.for_workspace(workspace.id).filter(status=InboxMessage.Status.UNREAD)
    counts = unread.aggregate(
        total=Count("id"), negative=Count("id", filter=Q(sentiment=InboxMessage.Sentiment.NEGATIVE))
    )
    if counts["total"]:
        total, negative = counts["total"], counts["negative"]
        items.append(
            {
                "tone": "blue",
                "icon": "message",
                "title": f"{total} unread message{'s' if total != 1 else ''}",
                "detail": f"{negative} negative" if negative else "",
                "action": "Open",
                "url": reverse("inbox:feed", kwargs={"workspace_id": workspace.id}),
            }
        )
    return items


def _up_next(workspace, tz, now, can_create):
    """The next week, one row per day, and the channels with nothing queued."""
    today = now.astimezone(tz).date()
    window_end = datetime.combine(today + timedelta(days=UPCOMING_DAYS), time.min, tzinfo=tz)

    scheduled = list(
        PlatformPost.objects.filter(
            post__workspace_id=workspace.id,
            status=PlatformPost.Status.SCHEDULED,
            scheduled_at__gte=now,
            scheduled_at__lt=window_end,
        )
        .select_related("post", "social_account")
        .order_by("scheduled_at")
    )

    by_day = defaultdict(dict)
    for pp in scheduled:
        local = pp.scheduled_at.astimezone(tz)
        entry = by_day[local.date()].setdefault(
            pp.post_id,
            {
                "when": local,
                "title": pp.post.title or pp.post.caption_snippet or "Untitled post",
                "accounts": [],
                "url": reverse("composer:compose_edit", kwargs={"workspace_id": workspace.id, "post_id": pp.post_id})
                + f"?account={pp.social_account_id}",
            },
        )
        entry["accounts"].append(pp.social_account)

    days = []
    for offset in range(UPCOMING_DAYS):
        day = today + timedelta(days=offset)
        entries = list(by_day.get(day, {}).values())
        days.append(
            {
                "label": "Today" if offset == 0 else "Tomorrow" if offset == 1 else day.strftime("%a %-d"),
                "entries": entries[:POSTS_SHOWN_PER_DAY],
                "more": max(0, len(entries) - POSTS_SHOWN_PER_DAY),
                "empty": not entries,
                "day_url": _publish_url(workspace.id, mode="calendar", view="day", date=day.isoformat()),
                "add_url": reverse("composer:compose", kwargs={"workspace_id": workspace.id})
                + f"?scheduled_date={day.isoformat()}&scheduled_time=09:00"
                if can_create
                else "",
            }
        )

    queued = {pp.social_account_id for pp in scheduled}
    quiet = [
        account.display_label
        for account in SocialAccount.objects.for_workspace(workspace.id)
        .filter(connection_status=SocialAccount.ConnectionStatus.CONNECTED, archived_at__isnull=True)
        .order_by("platform", "account_name")
        if account.id not in queued
    ]
    return {"days": days, "quiet_channels": quiet[:3], "quiet_extra": max(0, len(quiet) - 3)}


def _week_numbers(workspace, tz, now):
    today = now.astimezone(tz).date()
    start = datetime.combine(today - timedelta(days=today.weekday()), time.min, tzinfo=tz)
    end = start + timedelta(days=7)
    return PlatformPost.objects.filter(post__workspace_id=workspace.id).aggregate(
        published=Count(
            "post_id",
            filter=Q(status=PlatformPost.Status.PUBLISHED, published_at__gte=start, published_at__lt=end),
            distinct=True,
        ),
        scheduled=Count("post_id", filter=Q(status=PlatformPost.Status.SCHEDULED), distinct=True),
        in_review=Count("post_id", filter=Q(status__in=REVIEW_STATUSES), distinct=True),
        drafts=Count("post_id", filter=Q(status=PlatformPost.Status.DRAFT), distinct=True),
    )


@login_required
def home(request, workspace_id):
    workspace = request.workspace
    perms = membership_permissions(request)
    tz = _display_zone(workspace)
    now = timezone.now()

    has_channels = SocialAccount.objects.for_workspace(workspace.id).exists()
    has_posts = Post.objects.filter(workspace_id=workspace.id).exists()
    first_run = not has_channels and not has_posts

    context = {
        "workspace": workspace,
        "greeting": _greeting(request.user, now.astimezone(tz).hour),
        "today": now.astimezone(tz),
        "first_run": first_run,
        "can_create": perms.get("create_posts", False),
        # The checklist lives on this page; no floating copy over it.
        "hide_floating_checklist": True,
    }
    if not first_run:
        week = _week_numbers(workspace, tz, now)
        context.update(
            {
                "attention": _attention_items(workspace, perms, now),
                "up_next": _up_next(workspace, tz, now, perms.get("create_posts", False)),
                "week": [
                    {
                        "label": "Published",
                        "value": week["published"],
                        "url": _publish_url(workspace.id, mode="list", tab="sent"),
                    },
                    {
                        "label": "Scheduled",
                        "value": week["scheduled"],
                        "url": _publish_url(workspace.id, mode="list", tab="queue"),
                    },
                    {
                        "label": "In review",
                        "value": week["in_review"],
                        "url": _publish_url(workspace.id, mode="list", tab="approvals"),
                    },
                    {
                        "label": "Drafts",
                        "value": week["drafts"],
                        "url": _publish_url(workspace.id, mode="list", tab="drafts"),
                    },
                ],
            }
        )
        if perms.get("view_analytics", False):
            context["snapshot"] = channel_snapshot(workspace)
            context["snapshot_days"] = SNAPSHOT_DAYS
    return render(request, "home/index.html", context)
