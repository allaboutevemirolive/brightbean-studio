"""Warn before posting in a pattern that gets accounts flagged.

A new account was suspended after nine posts in a day, with the same text sent
to two other networks. Nothing here blocks a person: the composer shows these
before saving and lets them go ahead. Machine clients, which can't be asked,
are held to the daily limit (see ``apps.api.limits``).
"""

import datetime as dt
import difflib
import re
import zoneinfo

from django.conf import settings
from django.db.models.functions import Coalesce
from django.utils import timezone

from .models import PlatformPost

_URL = re.compile(r"https?://\S+")
_NOT_WORD = re.compile(r"[\W_]+")
_SIMILAR = 0.9
# How far either side of the new post to look for the same words.
_REPEAT_WINDOW = dt.timedelta(days=7)
_REPEAT_CANDIDATES = 500
_MAX_REPEAT_WARNINGS = 3
# Rows that will reach, or have reached, the platform.
_COUNTED = ("scheduled", "publishing", "published")


def _platform_ceiling(account) -> int:
    from apps.api.limits import PLATFORM_DAILY_POST_LIMIT

    return PLATFORM_DAILY_POST_LIMIT.get(account.platform, 50)


def is_new_account(account) -> bool:
    connected = getattr(account, "connected_at", None)
    days = settings.SAFETY_NEW_ACCOUNT_DAYS
    return connected is not None and connected > timezone.now() - dt.timedelta(days=days)


def daily_limit(account) -> int:
    """Posts a day this account should stay under: its own setting, else a default."""
    if account.daily_post_limit_override is not None:
        return account.daily_post_limit_override
    default = settings.SAFETY_NEW_ACCOUNT_DAILY_LIMIT if is_new_account(account) else settings.SAFETY_DAILY_LIMIT
    return min(default, _platform_ceiling(account))


def _zone(workspace) -> zoneinfo.ZoneInfo:
    return zoneinfo.ZoneInfo(workspace.effective_timezone or "UTC")


def _dated(queryset):
    """Annotate when each row went, or will go, out."""
    return queryset.annotate(goes_at=Coalesce("published_at", "scheduled_at", "post__scheduled_at"))


def posts_that_day(account, when: dt.datetime, *, exclude_post_id=None) -> int:
    """How many posts ``account`` already has on the workspace's date of ``when``."""
    zone = _zone(account.workspace)
    day = when.astimezone(zone).date()
    start = dt.datetime.combine(day, dt.time.min, tzinfo=zone)
    end = dt.datetime.combine(day + dt.timedelta(days=1), dt.time.min, tzinfo=zone)
    rows = _dated(PlatformPost.objects.filter(social_account=account, status__in=_COUNTED))
    rows = rows.filter(goes_at__gte=start, goes_at__lt=end)
    if exclude_post_id:
        rows = rows.exclude(post_id=exclude_post_id)
    return rows.count()


def _words(text: str) -> str:
    """``text`` reduced to what a reader would call the same message."""
    return _NOT_WORD.sub(" ", _URL.sub(" ", (text or "").lower())).strip()


def nearly_same(first: str, second: str) -> bool:
    a, b = _words(first), _words(second)
    if not a or not b:
        return False
    if a == b:
        return True
    matcher = difflib.SequenceMatcher(None, a, b, autojunk=False)
    # The cheap bounds rule out most pairs before the real comparison.
    return matcher.real_quick_ratio() >= _SIMILAR and matcher.quick_ratio() >= _SIMILAR and matcher.ratio() >= _SIMILAR


def _label(account) -> str:
    return f"{account.display_label} ({account.get_platform_display()})"


def _limit_warnings(targets, when, exclude_post_id) -> list[str]:
    warnings = []
    for account, _caption in targets:
        total = posts_that_day(account, when, exclude_post_id=exclude_post_id) + 1
        limit = daily_limit(account)
        if total > limit:
            day = when.astimezone(_zone(account.workspace))
            note = " It is a new account." if is_new_account(account) else ""
            warnings.append(
                f"{_label(account)} would have {total} posts on {day:%-d %b}; its daily limit is {limit}.{note}"
            )
    return warnings


def _cross_post_warning(targets) -> list[str]:
    repeated = [
        account
        for i, (account, caption) in enumerate(targets)
        if any(nearly_same(caption, other) for j, (_a, other) in enumerate(targets) if i != j)
    ]
    if not repeated:
        return []
    return [f"The same text is going to {len(repeated)} accounts: {', '.join(_label(a) for a in repeated)}."]


def _repeat_warnings(workspace, targets, when, exclude_post_id) -> list[str]:
    around = when or timezone.now()
    rows = _dated(
        PlatformPost.objects.filter(post__workspace=workspace, status__in=_COUNTED).select_related(
            "post", "social_account"
        )
    ).filter(goes_at__gte=around - _REPEAT_WINDOW, goes_at__lte=around + _REPEAT_WINDOW)
    if exclude_post_id:
        rows = rows.exclude(post_id=exclude_post_id)

    captions = {_words(caption): caption for _account, caption in targets}
    warnings, seen = [], set()
    for row in rows.order_by("-goes_at")[:_REPEAT_CANDIDATES]:
        if row.post_id in seen or not any(nearly_same(c, row.effective_caption) for c in captions.values()):
            continue
        seen.add(row.post_id)
        day = row.goes_at.astimezone(_zone(workspace))
        warnings.append(f"Nearly the same text as the post for {_label(row.social_account)} on {day:%-d %b at %H:%M}.")
        if len(warnings) == _MAX_REPEAT_WARNINGS:
            break
    return warnings


def schedule_warnings(workspace, targets, when=None, *, exclude_post_id=None) -> list[str]:
    """What is risky about sending ``targets``, a list of ``(account, caption)``.

    ``when`` is None for a queued post, whose slot isn't known yet.
    """
    if not targets:
        return []
    warnings = _limit_warnings(targets, when, exclude_post_id) if when else []
    warnings += _cross_post_warning(targets)
    warnings += _repeat_warnings(workspace, targets, when, exclude_post_id)
    return warnings


def csv_limit_warnings(workspace, accounts, rows, *, limit: int = 20) -> list[str]:
    """Days on which an import would take an account over its daily limit.

    ``rows`` holds ``(date, accounts)`` per dated row, and None for the rest.
    """
    planned: dict[tuple, int] = {}
    by_id = {account.id: account for account in accounts}
    for entry in rows:
        if entry is None:
            continue
        day, targets = entry
        for account in targets:
            planned[(account.id, day)] = planned.get((account.id, day), 0) + 1

    warnings = []
    for (account_id, day), added in sorted(planned.items(), key=lambda item: (item[0][1], str(item[0][0]))):
        account = by_id[account_id]
        noon = dt.datetime.combine(day, dt.time(12), tzinfo=_zone(workspace))
        total = posts_that_day(account, noon) + added
        if total > daily_limit(account):
            warnings.append(
                f"{_label(account)} would have {total} posts on {day:%-d %b}; its daily limit is {daily_limit(account)}."
            )
    if len(warnings) > limit:
        warnings = warnings[:limit] + [f"…and {len(warnings) - limit} more days over the limit."]
    return warnings


def stop_account(account) -> int:
    """Move everything scheduled for ``account`` to drafts. Returns how many.

    Each draft keeps its time, so it can be re-scheduled from the calendar.
    Recurring series that include the account are switched off, or they would
    put it back.
    """
    from django.db import transaction

    from apps.calendar.models import QueueEntry, RecurrenceRule

    from .services import sync_post_scheduled_at

    with transaction.atomic():
        rows = list(
            PlatformPost.objects.select_for_update(of=("self",))
            .filter(social_account=account, status="scheduled")
            .select_related("post")
        )
        for row in rows:
            row.transition_to("draft")
            if row.scheduled_at is None:
                row.scheduled_at = row.post.scheduled_at
            row.save(update_fields=[*PlatformPost.TRANSITION_FIELDS, "scheduled_at", "updated_at"])
        QueueEntry.objects.filter(queue__social_account=account, post_id__in=[r.post_id for r in rows]).delete()
        RecurrenceRule.objects.filter(post__platform_posts__social_account=account, is_active=True).update(
            is_active=False
        )
        for row in rows:
            sync_post_scheduled_at(row.post)
    return len(rows)
