"""Home's "Last 7 days" card: one compact row per channel with working analytics.

It reuses the analytics services, so a number here is the number the channel's
Analytics page shows. Channels are never added together: platforms report
different things (reach, views, follower totals), and a sum of unlike metrics
would say nothing true.
"""

import logging

from django.core.cache import cache
from django.urls import reverse

from apps.analytics import services
from apps.analytics.models import AccountInsightsSnapshot
from apps.composer.models import PlatformPost
from apps.social_accounts.models import AnalyticsPlatformConfig, SocialAccount

logger = logging.getLogger(__name__)

SNAPSHOT_DAYS = 7
MAX_CHANNELS = 4
# Synced hourly at best, so a few minutes of staleness is invisible and keeps
# Home from rebuilding several analytics bundles on every visit.
CACHE_SECONDS = 600


def _cache_key(workspace_id):
    return f"home:snapshot:{workspace_id}"


def _row(workspace_id, account):
    """The numbers for one channel, or a row that says nothing has synced yet."""
    row = {
        "account_id": str(account.id),
        "name": account.display_label,
        "platform": account.platform,
        "followers": account.follower_count,
        "url": reverse("analytics:account", kwargs={"workspace_id": workspace_id, "account_id": account.id}),
        "waiting": False,
        "new_followers": None,
        "new_followers_estimated": False,
        "engagement": None,
        "engagement_delta": None,
        "top": None,
    }
    has_posts = PlatformPost.objects.filter(
        social_account=account, status=PlatformPost.Status.PUBLISHED
    ).exists()
    has_snapshots = AccountInsightsSnapshot.objects.filter(social_account=account).exists()
    if account.platform != "youtube" and not has_posts and not has_snapshots:
        row["waiting"] = True
        return row

    bundle = services.account_analytics_bundle(account, SNAPSHOT_DAYS)

    # Without a single reported day, the derived figures are zero-filled: a
    # dash is honest, "0" and "0.0%" would claim the channel had no activity.
    has_signal = any(any(present) for present in bundle.get("present_map", {}).values())
    if has_signal:
        growth = services.follower_growth(account, SNAPSHOT_DAYS, bundle=bundle)
        if growth is not None and growth.available:
            row["new_followers"] = int(round(growth.value))
            row["new_followers_estimated"] = growth.estimated

        engagement = services.engagement_card(account, SNAPSHOT_DAYS, bundle=bundle)
        if engagement is not None and engagement["rate"].available and engagement["rate"].denominator is not None:
            rate = engagement["rate"]
            row["engagement"] = round(rate.value, 1)
            row["engagement_delta"] = rate.delta if rate.comparison_available else None

    table = services.all_posts_for(account, days_filter=SNAPSHOT_DAYS, sort_key=None, page_size=1)
    if table["rows"]:
        top = table["rows"][0]
        primary = table["primary"]
        label = next((m["label"] for m in table["metric_labels"] if m["key"] == primary), "")
        value = top["stats"].get(primary)
        row["top"] = {
            "caption": top["caption"][:80] or "Untitled post",
            "metric": label.lower(),
            "value": int(value) if value is not None else None,
            "url": reverse("analytics:post_detail", kwargs={"workspace_id": workspace_id, "post_id": top["post"].id}),
        }
    return row


def channel_snapshot(workspace):
    """Rows for up to ``MAX_CHANNELS`` channels (largest first), or ``[]``.

    A channel whose numbers can't be built is left out; Home must never fail
    because one platform's data is odd.
    """
    enabled = AnalyticsPlatformConfig.enabled_platforms()
    if not enabled:
        return []
    cached = cache.get(_cache_key(workspace.id))
    if cached is not None:
        return cached

    accounts = [
        account
        for account in SocialAccount.objects.for_workspace(workspace.id)
        .filter(connection_status=SocialAccount.ConnectionStatus.CONNECTED, archived_at__isnull=True)
        .order_by("-follower_count", "platform", "account_name")
        if services.analytics_availability(account.platform, enabled) is None
    ][:MAX_CHANNELS]

    rows = []
    for account in accounts:
        try:
            rows.append(_row(workspace.id, account))
        except Exception:
            logger.exception("Home snapshot skipped account %s", account.id)
    cache.set(_cache_key(workspace.id), rows, CACHE_SECONDS)
    return rows
