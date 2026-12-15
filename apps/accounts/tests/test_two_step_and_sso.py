"""Two-step sign-in, and what must not get around it."""

import re

import pytest
from allauth.mfa.models import Authenticator
from allauth.mfa.totp.internal.auth import (
    TOTP,
    format_hotp_value,
    generate_totp_secret,
    hotp_value,
    yield_hotp_counters_from_time,
)
from django.core.cache import cache
from django.urls import reverse

PASSWORD = "testpass123"


@pytest.fixture(autouse=True)
def _fresh_login_rate_limit():
    """The login limiter counts per IP in the cache, shared with every other test."""
    cache.clear()


def _enable_totp(user) -> str:
    secret = generate_totp_secret()
    TOTP.activate(user, secret)
    return secret


def _code(secret: str) -> str:
    counter = next(yield_hotp_counters_from_time())
    return format_hotp_value(hotp_value(secret, counter))


@pytest.mark.django_db
def test_the_secret_is_stored_encrypted(user):
    secret = _enable_totp(user)

    stored = Authenticator.objects.get(user=user).data["secret"]

    assert secret not in stored


@pytest.mark.django_db
def test_a_password_alone_no_longer_signs_in(client, user):
    secret = _enable_totp(user)

    response = client.post(reverse("account_login"), {"login": user.email, "password": PASSWORD})

    assert response.status_code == 302 and "/accounts/2fa/authenticate/" in response.url
    assert "_auth_user_id" not in client.session

    client.post(reverse("mfa_authenticate"), {"code": _code(secret)})
    assert client.session["_auth_user_id"] == str(user.pk)


@pytest.mark.django_db
def test_a_user_can_turn_it_on_without_a_verified_email(client, user):
    client.post(reverse("account_login"), {"login": user.email, "password": PASSWORD})

    response = client.get(reverse("mfa_activate_totp"), follow=True)
    if response.redirect_chain:
        # allauth asks for the password again before changing sign-in factors.
        assert "/accounts/reauthenticate/" in response.redirect_chain[-1][0]
        client.post(reverse("account_reauthenticate"), {"password": PASSWORD})
        response = client.get(reverse("mfa_activate_totp"))

    assert response.status_code == 200
    assert "<svg" in response.content.decode() or "data:image" in response.content.decode()


@pytest.mark.django_db
def test_the_admin_login_goes_through_the_normal_one(client):
    response = client.get("/admin/login/")

    assert response.status_code == 302 and response.url.startswith(reverse("account_login"))


@pytest.mark.django_db
def test_a_portal_link_does_not_skip_the_second_step(client, user, organization):
    from apps.client_portal.models import MagicLinkToken
    from apps.workspaces.models import Workspace

    _enable_totp(user)
    workspace = Workspace.objects.create(organization=organization, name="ws")
    token = MagicLinkToken.objects.create(user=user, workspace=workspace)

    response = client.post(f"/portal/{token.token}/")

    assert response.url == reverse("account_login")
    assert "_auth_user_id" not in client.session


@pytest.mark.django_db
def test_single_sign_on_appears_on_the_login_page_when_configured(client, settings):
    settings.SOCIALACCOUNT_PROVIDERS = {
        "openid_connect": {
            "APPS": [
                {
                    "provider_id": "sso",
                    "name": "Acme portal",
                    "client_id": "id",
                    "secret": "s",
                    "settings": {"server_url": "https://id.example.com"},
                }
            ]
        }
    }

    page = client.get(reverse("account_login")).content.decode()

    assert "Log in with Acme portal" in page
    assert "/accounts/oidc/sso/login/" in page


def _inputs(html: str) -> set[str]:
    """Names of the form inputs on a page."""
    return set(re.findall(r'<input[^>]*\bname="([^"]+)"', html))


@pytest.mark.django_db
def test_the_pages_submit_what_is_typed(client, user):
    """Posting straight to the views can't tell that a template dropped a name."""
    client.post(reverse("account_login"), {"login": user.email, "password": PASSWORD})
    client.logout()
    client.force_login(user)

    reauth = client.get(reverse("account_reauthenticate")).content.decode()
    assert "password" in _inputs(reauth)

    client.post(reverse("account_reauthenticate"), {"password": PASSWORD})
    activate = client.get(reverse("mfa_activate_totp")).content.decode()
    assert "code" in _inputs(activate)

    _enable_totp(user)
    client.logout()
    client.post(reverse("account_login"), {"login": user.email, "password": PASSWORD})
    challenge = client.get(reverse("mfa_authenticate")).content.decode()
    assert "code" in _inputs(challenge)
