"""Change many upcoming posts at once: download a CSV, edit it, upload it.

``plan`` says what an upload would do and ``apply`` does it, from the same
rows. Nothing is applied unless every row is acceptable, and apply plans again
first, so a preview that has gone stale can't be acted on.
"""

import csv
import zoneinfo
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import cast

from django.db import transaction
from django.db.models.functions import Coalesce
from django.utils import timezone

from .models import PlatformPost
from .safety import daily_limit
from .services import _require_approval_gate_passes, sync_post_scheduled_at
from .trash import trash_platform_posts

COLUMNS = ("id", "account", "platform", "status", "date", "time", "caption", "action")
EDITABLE = ("draft", "approved", "scheduled")
ACTIONS = ("", "draft", "delete")
MAX_ROWS = 2000
_FORMULA_STARTS = ("=", "+", "-", "@")


@dataclass
class Change:
    row: PlatformPost
    action: str = ""
    caption: str | None = None
    when: datetime | None = None
    # Human-readable "what changes", for the preview.
    notes: list[str] = field(default_factory=list)


@dataclass
class Plan:
    changes: list[Change] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


def _zone(workspace) -> zoneinfo.ZoneInfo:
    return zoneinfo.ZoneInfo(workspace.effective_timezone or "UTC")


def _rows(workspace):
    return (
        PlatformPost.objects.filter(post__workspace=workspace)
        .annotate(goes_at=Coalesce("scheduled_at", "post__scheduled_at"))
        .select_related("post", "post__author", "social_account")
    )


def editable_rows(workspace, *, since: date, until: date):
    """Upcoming posts dated within the range, soonest first."""
    zone = _zone(workspace)
    start = datetime.combine(since, datetime.min.time(), tzinfo=zone)
    end = datetime.combine(until + timedelta(days=1), datetime.min.time(), tzinfo=zone)
    return list(
        _rows(workspace)
        .filter(status__in=EDITABLE, goes_at__gte=start, goes_at__lt=end)
        .order_by("goes_at", "social_account__account_name")[:MAX_ROWS]
    )


def _as_row(workspace, post) -> dict:
    local = post.goes_at.astimezone(_zone(workspace)) if post.goes_at else None
    return {
        "id": str(post.pk),
        "account": post.social_account.display_label,
        "platform": post.social_account.platform,
        "status": post.status,
        "date": local.strftime("%Y-%m-%d") if local else "",
        "time": local.strftime("%H:%M") if local else "",
        "caption": post.effective_caption or "",
        "action": "",
    }


def _guard(value: str) -> str:
    """Stop a spreadsheet running a caption as a formula. ``_unguard`` reverses it."""
    return f"'{value}" if value.startswith(_FORMULA_STARTS) else value


def _unguard(value: str) -> str:
    return value[1:] if value[:1] == "'" and value[1:2] in _FORMULA_STARTS else value


def write_csv(out, workspace, posts) -> None:
    writer = csv.DictWriter(out, fieldnames=COLUMNS)
    writer.writeheader()
    for post in posts:
        writer.writerow({key: _guard(value) for key, value in _as_row(workspace, post).items()})


def read_csv(text: str) -> list[dict]:
    """The uploaded rows. Raises ``ValueError`` when it isn't a bulk-edit file."""
    reader = csv.DictReader(text.splitlines(keepends=True))
    missing = {"id", "date", "time", "caption"} - set(reader.fieldnames or ())
    if missing:
        raise ValueError(f"The file has no {', '.join(sorted(missing))} column. Start from a downloaded file.")
    rows = [
        {
            key: _unguard((row.get(key) or "").replace("\r\n", "\n"))
            for key in ("id", "date", "time", "caption", "action")
        }
        for row in reader
    ]
    if len(rows) > MAX_ROWS:
        raise ValueError(f"At most {MAX_ROWS} rows at a time.")
    return rows


def shifted_day_rows(workspace, *, source: date, target: date) -> list[dict]:
    """Rows that move every scheduled post on ``source`` to ``target``, same times."""
    posts = editable_rows(workspace, since=source, until=source)
    return [_as_row(workspace, p) | {"date": target.isoformat()} for p in posts if p.status == "scheduled"]


def _parse_when(day: str, clock: str, zone) -> datetime:
    parsed = datetime.strptime(day.strip(), "%Y-%m-%d")
    hours, minutes = clock.strip().split(":")[:2]
    return parsed.replace(hour=int(hours), minute=int(minutes), tzinfo=zone)


def plan(workspace, rows: list[dict], *, may_edit) -> Plan:
    """What ``rows`` would change. ``may_edit(post)`` is the caller's permission."""
    result = Plan()
    zone = _zone(workspace)
    try:
        _require_approval_gate_passes(workspace)
    except ValueError:
        review_required = True
    else:
        review_required = False

    by_id = {str(p.pk): p for p in _rows(workspace).filter(pk__in=[r["id"] for r in rows if _is_uuid(r["id"])])}
    seen = set()
    for number, data in enumerate(rows, start=2):
        post = by_id.get(data["id"].strip())
        if post is None:
            result.errors.append(f"Row {number}: no such post in this workspace.")
            continue
        if post.pk in seen:
            result.errors.append(f"Row {number}: the same post is listed twice.")
            continue
        seen.add(post.pk)
        change = _plan_row(workspace, post, data, number, zone, review_required, may_edit, result.errors)
        if change and (change.action or change.notes):
            result.changes.append(change)

    result.warnings = _limit_warnings(workspace, result.changes)
    return result


def _is_uuid(value: str) -> bool:
    import uuid

    try:
        uuid.UUID(value.strip())
    except ValueError:
        return False
    return True


def _plan_row(workspace, post, data, number, zone, review_required, may_edit, errors) -> Change | None:
    current = _as_row(workspace, post)
    action = data.get("action", "").strip().lower()
    caption = data["caption"]
    wants_caption = caption.strip() != current["caption"].strip()
    wants_time = (data["date"].strip(), data["time"].strip()) != (current["date"], current["time"])
    if not (action or wants_caption or wants_time):
        return None

    label = f"Row {number}"
    if action not in ACTIONS:
        errors.append(f"{label}: action must be empty, draft or delete.")
    elif post.status not in EDITABLE:
        errors.append(f"{label}: this post is {post.get_status_display().lower()} and can't be changed here.")
    elif not may_edit(post.post):
        errors.append(f"{label}: you don't have permission to edit this post.")
    else:
        change = Change(row=post, action=action)
        if action == "delete":
            change.notes.append("delete (goes to Trash)")
            return change
        if action == "draft" and post.status != "draft":
            change.notes.append("move to drafts")
        if wants_caption:
            length = post.social_account.caption_wire_length(caption)
            if not caption.strip():
                errors.append(f"{label}: the caption is empty.")
            elif length > post.social_account.char_limit:
                errors.append(
                    f"{label}: the caption is {length} characters; the limit is {post.social_account.char_limit}."
                )
            elif review_required and post.status != "draft":
                errors.append(f"{label}: this workspace requires approval, so edit the text in the composer.")
            else:
                change.caption = caption
                change.notes.append("new caption")
        if wants_time:
            try:
                when = _parse_when(data["date"], data["time"], zone)
            except ValueError:
                errors.append(f"{label}: give the date as YYYY-MM-DD and the time as HH:MM.")
            else:
                if post.status == "scheduled" and action != "draft" and when <= timezone.now():
                    errors.append(f"{label}: that time has passed.")
                else:
                    change.when = when
                    before = f"{current['date']} {current['time']}".strip() or "no time"
                    change.notes.append(f"{before} → {when:%Y-%m-%d %H:%M}")
        return change
    return None


def _limit_warnings(workspace, changes: list[Change]) -> list[str]:
    """Days the changes would take an account over its daily limit."""
    zone = _zone(workspace)
    moved = [c for c in changes if c.when and not c.action and c.row.status == "scheduled"]
    if not moved:
        return []
    touched = [c.row.pk for c in changes]
    counts: dict = {}
    for change in moved:
        when = cast(datetime, change.when)  # ``moved`` holds only timed changes
        key = (change.row.social_account, when.astimezone(zone).date())
        counts[key] = counts.get(key, 0) + 1

    warnings = []
    for (account, day), arriving in sorted(counts.items(), key=lambda item: (item[0][1], item[0][0].display_label)):
        start = datetime.combine(day, datetime.min.time(), tzinfo=zone)
        staying = (
            _rows(workspace)
            .filter(
                social_account=account,
                status__in=("scheduled", "publishing", "published"),
                goes_at__gte=start,
                goes_at__lt=start + timedelta(days=1),
            )
            .exclude(pk__in=touched)
            .count()
        )
        total, limit = staying + arriving, daily_limit(account)
        if total > limit:
            warnings.append(
                f"{account.display_label} would have {total} posts on {day:%-d %b}; its daily limit is {limit}."
            )
    return warnings


@transaction.atomic
def apply(workspace, rows: list[dict], *, may_edit, user=None) -> int:
    """Make the changes in ``rows``. Raises ``ValueError`` and changes nothing on any error."""
    from apps.calendar.models import QueueEntry

    # Lock first so the plan below describes what is about to be written.
    list(PlatformPost.objects.select_for_update().filter(pk__in=[r["id"] for r in rows if _is_uuid(r["id"])]))
    planned = plan(workspace, rows, may_edit=may_edit)
    if planned.errors:
        raise ValueError(planned.errors[0])

    for change in planned.changes:
        row, post = change.row, change.row.post
        if change.action == "delete":
            QueueEntry.objects.filter(post=post, queue__social_account=row.social_account).delete()
            trash_platform_posts(post, [row], user=user)
            continue

        fields = {"updated_at"}
        if change.caption is not None:
            # Alone on its post, the text is the post's; otherwise it is this
            # channel's own, so the other channels keep theirs.
            if post.platform_posts.count() == 1:
                post.caption = change.caption
                post.save(update_fields=["caption", "updated_at"])
                row.platform_specific_caption = None
            else:
                row.platform_specific_caption = change.caption
            fields.add("platform_specific_caption")
            if row.status == "approved":
                row.transition_to("pending_review")
                fields.update(PlatformPost.TRANSITION_FIELDS)
        if change.when is not None:
            row.scheduled_at = change.when
            fields.add("scheduled_at")
            QueueEntry.objects.filter(post=post, queue__social_account=row.social_account).update(
                assigned_slot_datetime=change.when
            )
        if change.action == "draft" and row.status != "draft" and row.can_transition_to("draft"):
            row.transition_to("draft")
            fields.update(PlatformPost.TRANSITION_FIELDS)
            QueueEntry.objects.filter(post=post, queue__social_account=row.social_account).delete()
        row.save(update_fields=list(fields))
        sync_post_scheduled_at(post)
    return len(planned.changes)
