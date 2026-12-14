"""Find a post we may already have published, before publishing it again.

A publish that fails with a server error or a dropped connection leaves the
outcome unknown: the platform may have taken the post and lost the reply.
Retrying blind is how one post goes out twice.
"""

import html
import re
from collections.abc import Iterable
from datetime import UTC, datetime

from dateutil import parser as date_parser

_TAG = re.compile(r"<[^>]+>")


def comparable_text(text: str) -> str:
    """``text`` with all whitespace removed, so re-wrapping doesn't hide a match."""
    return "".join((text or "").split())


def plain_text(markup: str) -> str:
    """The text of an HTML fragment (Mastodon returns statuses as HTML)."""
    return html.unescape(_TAG.sub("", (markup or "").replace("<br", " <br").replace("</p>", " </p>")))


def parse_timestamp(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        parsed = date_parser.isoparse(value)
    except (ValueError, TypeError, OverflowError):
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def match_recent_post(items: Iterable[tuple], *, text: str, since: datetime) -> str | None:
    """The id of the first ``(id, text, created_at_string)`` matching ``text`` since ``since``."""
    wanted = comparable_text(text)
    if not wanted:
        return None
    for post_id, body, created in items:
        created_at = parse_timestamp(created)
        if post_id and created_at and created_at >= since and comparable_text(body) == wanted:
            return str(post_id)
    return None
