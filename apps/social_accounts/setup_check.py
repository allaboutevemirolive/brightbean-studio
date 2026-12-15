"""What is still missing before the Meta platforms can be connected and used.

Only what Studio can know from its own settings and from what Meta told it at
connect time. Settings that live in Meta's dashboard are listed as things to
compare, not claimed to be checked.
"""

from django.conf import settings
from django.urls import reverse

from providers import get_provider

from .models import SocialAccount
from .provider_factory import apply_analytics_scope_flag

META_PLATFORMS = (
    ("facebook", "Facebook Page", "PLATFORM_FACEBOOK_APP_ID / _SECRET"),
    ("instagram", "Instagram (via a Facebook Page)", "PLATFORM_FACEBOOK_APP_ID / _SECRET"),
    ("instagram_login", "Instagram (Direct)", "PLATFORM_INSTAGRAM_APP_ID / _SECRET"),
    ("threads", "Threads", "PLATFORM_THREADS_APP_ID / _SECRET"),
)
# Where each platform's live updates are sent, and the setting that proves it.
_WEBHOOKS = {
    "facebook": ("inbox_webhooks:webhook_facebook", "FACEBOOK_WEBHOOK_VERIFY_TOKEN"),
    "instagram": ("inbox_webhooks:webhook_facebook", "FACEBOOK_WEBHOOK_VERIFY_TOKEN"),
    "instagram_login": ("inbox_webhooks:webhook_instagram_login", "INSTAGRAM_LOGIN_WEBHOOK_VERIFY_TOKEN"),
}
_LOCAL_HOSTS = ("localhost", "127.0.0.1", "0.0.0.0", "[::1]")


def app_url_problem() -> str:
    url = getattr(settings, "APP_URL", "")
    if not url.startswith("https://"):
        return "APP_URL must start with https://. Meta refuses other redirect addresses."
    if any(host in url for host in _LOCAL_HOSTS):
        return "APP_URL points at this machine; Meta can't reach it."
    return ""


def check_platform(request, workspace, platform: str, label: str, env_names: str, *, configured: set) -> dict:
    """One platform's checklist."""
    from .views import _build_redirect_uri  # the address OAuth will actually send

    checks = []
    has_credentials = platform in configured
    checks.append(
        {
            "ok": has_credentials,
            "text": "App ID and secret are set."
            if has_credentials
            else f"Set {env_names} (or add them in the admin), then restart.",
        }
    )

    provider = get_provider(platform, {"client_id": "-", "app_id": "-"})
    apply_analytics_scope_flag(provider, platform)
    scopes = list(getattr(provider, "oauth_scopes", provider.required_scopes))
    if platform == "facebook" and not settings.PLATFORM_FACEBOOK_MESSENGER_ENABLED:
        scopes = [s for s in scopes if s != "pages_messaging"]
    if platform == "instagram" and not settings.PLATFORM_INSTAGRAM_FACEBOOK_DM_SCOPES_ENABLED:
        scopes = [s for s in scopes if s != "instagram_manage_messages"]

    webhook = None
    if platform in _WEBHOOKS:
        route, setting = _WEBHOOKS[platform]
        webhook = request.build_absolute_uri(reverse(route))
        set_ = bool(getattr(settings, setting, ""))
        checks.append(
            {
                "ok": set_,
                "text": f"{setting} is set."
                if set_
                else f"Set {setting} to any long random text, and enter the same in Meta's webhook settings.",
            }
        )

    accounts = []
    for account in SocialAccount.objects.filter(workspace=workspace, platform=platform, archived_at__isnull=True):
        problems = []
        if account.connection_status != SocialAccount.ConnectionStatus.CONNECTED:
            problems.append(account.last_error or "The connection needs attention.")
        if account.connection_missing_scopes:
            problems.append(f"Connected without {', '.join(account.connection_missing_scopes)}.")
        if account.analytics_needs_reconnect:
            problems.append("Reconnect for analytics.")
        if account.webhooks_active is False:
            problems.append("Live inbox updates are off.")
        accounts.append({"name": account.display_label, "problems": problems})

    return {
        "label": label,
        "checks": checks,
        "redirect_uri": _build_redirect_uri(request, platform),
        "webhook_url": webhook,
        "scopes": scopes,
        "accounts": accounts,
    }
