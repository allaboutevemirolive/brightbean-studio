"""Compare groups of posts, and hand the numbers out as CSV.

YouTube is left out of both: its API terms don't allow figures we derive from
its data, and a rate per 1,000 views is one.
"""

import csv
import zoneinfo
from datetime import date, datetime, time, timedelta

from django.db.models import Max

from apps.composer.models import PlatformPost

from .models import PostInsightsHourly, PostInsightsSnapshot

# Platforms name the same thing differently; the first key present wins.
_VIEW_KEYS = ("views", "impressions", "reach")
_REPLY_KEYS = ("replies", "comments")
EXPORT_METRICS = (
    "views",
    "impressions",
    "reach",
    "likes",
    "reactions",
    "replies",
    "comments",
    "reposts",
    "shares",
    "saves",
    "clicks",
)
MAX_POSTS = 5000
# Spreadsheet programs run a cell that starts like a formula.
_FORMULA_STARTS = ("=", "+", "-", "@", "\t", "\r")


def _first(stats: dict, keys) -> float | None:
    for key in keys:
        if key in stats:
            return stats[key]
    return None


def published_posts(workspace, *, since: date, until: date, account_ids=()) -> list[PlatformPost]:
    """Posts published on workspace dates ``since`` to ``until``, oldest first."""
    zone = zoneinfo.ZoneInfo(workspace.effective_timezone or "UTC")
    rows = PlatformPost.objects.filter(
        post__workspace=workspace,
        status=PlatformPost.Status.PUBLISHED,
        published_at__gte=datetime.combine(since, time.min, tzinfo=zone),
        published_at__lt=datetime.combine(until + timedelta(days=1), time.min, tzinfo=zone),
    ).exclude(social_account__platform="youtube")
    if account_ids:
        rows = rows.filter(social_account_id__in=account_ids)
    return list(rows.select_related("post", "social_account").order_by("published_at")[:MAX_POSTS])


def _latest_stats(post_ids) -> dict:
    """``{post_id: {metric: newest value}}``."""
    rows = (
        PostInsightsSnapshot.objects.filter(platform_post_id__in=post_ids)
        .order_by("date")
        .values_list("platform_post_id", "metric_key", "value")
    )
    stats: dict = {}
    for post_id, key, value in rows.iterator():
        stats.setdefault(post_id, {})[key] = value
    return stats


def _stats_at(post_ids, hours: int) -> dict:
    """Each post's figures as they stood ``hours`` after it went out."""
    rows = (
        PostInsightsHourly.objects.filter(platform_post_id__in=post_ids, hour__lte=hours)
        .order_by("hour")
        .values_list("platform_post_id", "metric_key", "value")
    )
    stats: dict = {}
    for post_id, key, value in rows.iterator():
        stats.setdefault(post_id, {})[key] = value
    return stats


def _own_replies(post: PlatformPost, stats: dict) -> int:
    """Replies the platform counts that we wrote ourselves.

    The platform's own flag where the sync could read it; never less than what
    Studio knows it posted (the first comment, and part 2 of a thread).
    """
    known = int(post.first_comment_status == PlatformPost.FirstCommentStatus.POSTED)
    known += int(len(post.thread_progress or []) > 1)
    return max(int(stats.get("own_replies", 0)), known)


def post_rows(workspace, posts, *, exclude_own: bool = True, at_hours: int | None = None) -> list[dict]:
    """One dict per post with its figures. Posts without figures are included."""
    ids = [post.pk for post in posts]
    stats = _stats_at(ids, at_hours) if at_hours else _latest_stats(ids)
    zone = zoneinfo.ZoneInfo(workspace.effective_timezone or "UTC")
    rows = []
    for post in posts:
        values = stats.get(post.pk, {})
        replies = _first(values, _REPLY_KEYS)
        own = _own_replies(post, values) if replies is not None else 0
        counted = max(replies - own, 0) if exclude_own and replies is not None else replies
        rows.append(
            {
                "post": post,
                "published": post.published_at.astimezone(zone),
                "account": post.social_account,
                "caption": post.effective_caption or "",
                "tags": post.post.tags or [],
                "stats": values,
                "has_data": bool(values),
                "views": _first(values, _VIEW_KEYS),
                "likes": _first(values, ("likes", "reactions")),
                "replies": replies,
                "own_replies": own,
                "counted_replies": counted,
            }
        )
    return rows


def _per_thousand(part: float, views: float) -> float | None:
    return round(part * 1000 / views, 2) if views else None


def group_rows(rows: list[dict], *, by: str, tags=()) -> list[dict]:
    """Totals per tag (a post with two tags counts in both) or per day."""
    groups: dict = {}
    for row in rows:
        picked = [t for t in row["tags"] if not tags or t in tags]
        for name in picked if by == "tag" else [row["published"].date()]:
            groups.setdefault(name, []).append(row)

    totals = []
    for name, members in sorted(groups.items()):
        measured = [r for r in members if r["has_data"]]
        views = sum(r["views"] or 0 for r in measured)
        replies = sum(r["counted_replies"] or 0 for r in measured)
        likes = sum(r["likes"] or 0 for r in measured)
        totals.append(
            {
                "name": name,
                "posts": len(members),
                "without_data": len(members) - len(measured),
                "views": int(views),
                "views_per_post": round(views / len(measured)) if measured else 0,
                "replies": int(replies),
                "likes": int(likes),
                "replies_per_1000": _per_thousand(replies, views),
                "likes_per_1000": _per_thousand(likes, views),
            }
        )
    return totals


def summarize(rows: list[dict], *, by: str, tags=()) -> dict:
    """Totals for the whole comparison, counting each post once.

    Summing the groups would count a post with two tags twice, so this works
    from the posts themselves, using the same inclusion rule as ``group_rows``
    (by tag, only posts with a picked tag; by day, every post).
    """
    included = [r for r in rows if any(not tags or t in tags for t in r["tags"])] if by == "tag" else list(rows)
    measured = [r for r in included if r["has_data"]]
    views = sum(r["views"] or 0 for r in measured)
    replies = sum(r["counted_replies"] or 0 for r in measured)
    return {
        "posts": len(included),
        "without_data": len(included) - len(measured),
        "views": int(views),
        "replies": int(replies),
        "replies_per_1000": _per_thousand(replies, views),
    }


def _safe_cell(value):
    if isinstance(value, str) and value.startswith(_FORMULA_STARTS):
        return "'" + value
    return "" if value is None else value


def write_posts_csv(out, rows: list[dict]) -> None:
    writer = csv.writer(out)
    writer.writerow(
        ["published_at", "platform", "account", "caption", "tags", "platform_post_id"]
        + list(EXPORT_METRICS)
        + ["own_replies", "replies_excluding_own", "replies_per_1000_views"]
    )
    for row in rows:
        others = max(row["replies"] - row["own_replies"], 0) if row["replies"] is not None else None
        rate = _per_thousand(others, row["views"]) if others is not None else None
        cells = [
            row["published"].isoformat(timespec="minutes"),
            row["account"].platform,
            row["account"].display_label,
            row["caption"],
            ", ".join(row["tags"]),
            row["post"].platform_post_id,
            *(row["stats"].get(key) for key in EXPORT_METRICS),
            row["own_replies"] if row["replies"] is not None else None,
            others,
            rate,
        ]
        writer.writerow([_safe_cell(cell) for cell in cells])


def write_hourly_csv(out, rows: list[dict]) -> None:
    """One line per post, hour after publishing and metric."""
    writer = csv.writer(out)
    writer.writerow(["published_at", "account", "caption", "hours_after_publishing", "metric", "value"])
    by_id = {row["post"].pk: row for row in rows}
    hourly = PostInsightsHourly.objects.filter(platform_post_id__in=by_id).order_by(
        "platform_post_id", "hour", "metric_key"
    )
    for point in hourly.iterator():
        row = by_id[point.platform_post_id]
        cells = [
            row["published"].isoformat(timespec="minutes"),
            row["account"].display_label,
            row["caption"],
            point.hour,
            point.metric_key,
            point.value,
        ]
        writer.writerow([_safe_cell(cell) for cell in cells])


def first_hours(post: PlatformPost, metrics: list[str]) -> dict:
    """``{"hours": [...], "series": {metric: [value or None]}}`` for one post."""
    points = PostInsightsHourly.objects.filter(platform_post=post, metric_key__in=metrics)
    last = points.aggregate(last=Max("hour"))["last"]
    if last is None:
        return {"hours": [], "rows": []}
    table: dict[int, dict] = {}
    for hour, key, value in points.values_list("hour", "metric_key", "value"):
        table.setdefault(hour, {})[key] = value
    return {
        "hours": sorted(table),
        "rows": [{"hour": hour, "values": [table[hour].get(key) for key in metrics]} for hour in sorted(table)],
    }
