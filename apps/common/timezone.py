"""Which clock a page is shown in.

Everything is stored in UTC (``TIME_ZONE = "UTC"``), so a template that formats a
datetime with no ``{% timezone %}`` block prints UTC. Activating the workspace's
zone for the whole request makes the workspace clock the default everywhere,
rather than something each template has to remember to ask for.
"""

import zoneinfo

from django.utils import timezone

# Machine clients: their datetimes are serialised with explicit offsets, and a
# browser session cookie that happens to ride along must not change what a
# ``__date`` filter means there.
_UTC_PATH_PREFIXES = ("/api/",)


def zone_or_none(name: str | None) -> zoneinfo.ZoneInfo | None:
    """Return the ``ZoneInfo`` for ``name``, or None when it names no real zone."""
    if not name:
        return None
    try:
        return zoneinfo.ZoneInfo(name)
    except (ValueError, zoneinfo.ZoneInfoNotFoundError):
        return None


class ActiveTimezoneMiddleware:
    """Activate the workspace's (else the organisation's) time zone.

    Runs after ``RBACMiddleware``, whose ``process_view`` resolves the workspace
    named in the URL. Pages with no workspace in the URL (the organisation
    calendar, settings) use the organisation's default zone.
    """

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        try:
            return self.get_response(request)
        finally:
            timezone.deactivate()

    def process_view(self, request, view_func, view_args, view_kwargs):
        if request.path.startswith(_UTC_PATH_PREFIXES):
            return None

        workspace = getattr(request, "workspace", None)
        org = getattr(request, "org", None)

        name = None
        if workspace is not None and ("workspace_id" in view_kwargs or org is None):
            name = workspace.effective_timezone
        elif org is not None:
            name = org.default_timezone

        zone = zone_or_none(name)
        if zone is not None:
            timezone.activate(zone)
        return None
