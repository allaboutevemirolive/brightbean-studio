"""Disconnect an account without deleting what was done with it."""

from django.db import transaction
from django.utils import timezone

from apps.composer.safety import stop_account

from .models import SocialAccount


@transaction.atomic
def archive_account(account: SocialAccount) -> None:
    """Forget the credentials and stop the schedule; keep posts and analytics.

    Reconnecting the same account brings the row back to life. Written with
    ``update()`` so dropping the tokens doesn't start an analytics backfill.
    """
    stop_account(account)
    now = timezone.now()
    SocialAccount.objects.filter(pk=account.pk).update(
        connection_status=SocialAccount.ConnectionStatus.DISCONNECTED,
        archived_at=now,
        oauth_access_token="",
        oauth_refresh_token="",
        oauth_facebook_user_access_token="",
        token_expires_at=None,
        facebook_user_token_expires_at=None,
        last_error="",
        last_error_reason="",
        last_error_advice="",
        webhooks_active=None,
        webhook_error="",
        webhook_error_detail="",
        webhook_needs_reconnect=False,
        analytics_needs_reconnect=False,
        missing_scopes=[],
        updated_at=now,
    )
