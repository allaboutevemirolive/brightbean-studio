"""Alerts that reach someone who isn't looking at the app: Telegram, Slack, webhook.

Addresses and tokens are the user's own, so every send treats them as untrusted:
public hosts only, no redirects, and nothing secret in an error or a log line.
"""

import logging
import re

import httpx

from apps.common.validators import is_safe_url

from .models import AlertDestination, Channel

TELEGRAM_API = "https://api.telegram.org"
_TELEGRAM_TOKEN = re.compile(r"^\d+:[A-Za-z0-9_-]{20,}$")
_TELEGRAM_CHAT = re.compile(r"^(-?\d+|@[A-Za-z0-9_]{4,})$")
_TIMEOUT = 10.0
# Telegram refuses a longer message outright.
_MAX_TEXT = 4000


def _is_not_telegram(record) -> bool:
    # httpx logs every request URL, and Telegram's carries the bot token.
    return "api.telegram.org" not in record.getMessage()


logging.getLogger("httpx").addFilter(_is_not_telegram)


def destination_for(user) -> AlertDestination | None:
    return AlertDestination.objects.filter(user=user).first()


def is_configured(destination: AlertDestination | None, channel: str) -> bool:
    if destination is None:
        return False
    if channel == Channel.TELEGRAM:
        return bool(destination.telegram_bot_token and destination.telegram_chat_id)
    if channel == Channel.SLACK:
        return bool(destination.slack_webhook_url)
    if channel == Channel.WEBHOOK:
        return bool(destination.webhook_url)
    return False


def validate_telegram(token: str, chat_id: str) -> list[str]:
    errors = []
    if token and not _TELEGRAM_TOKEN.match(token):
        errors.append("That doesn't look like a Telegram bot token.")
    if chat_id and not _TELEGRAM_CHAT.match(chat_id):
        errors.append("The Telegram chat ID is a number, or @name for a channel.")
    return errors


def _post(url: str, *, service: str, **kwargs) -> None:
    """POST without following redirects; errors name the service, never the URL."""
    try:
        response = httpx.post(url, timeout=_TIMEOUT, follow_redirects=False, **kwargs)
    except httpx.HTTPError:
        raise RuntimeError(f"{service} could not be reached") from None
    if response.status_code >= 300:
        raise RuntimeError(f"{service} returned HTTP {response.status_code}")


def send_telegram(destination: AlertDestination, text: str) -> None:
    token = destination.telegram_bot_token
    if not _TELEGRAM_TOKEN.match(token):
        raise RuntimeError("The Telegram bot token is not valid")
    _post(
        f"{TELEGRAM_API}/bot{token}/sendMessage",
        service="Telegram",
        json={
            "chat_id": destination.telegram_chat_id,
            "text": text[:_MAX_TEXT],
            "disable_web_page_preview": True,
        },
    )


def send_slack(destination: AlertDestination, text: str) -> None:
    url = destination.slack_webhook_url
    if not url.startswith("https://") or not is_safe_url(url):
        raise RuntimeError("The Slack webhook must be a public https URL")
    _post(url, service="Slack", json={"text": text[:_MAX_TEXT]})
