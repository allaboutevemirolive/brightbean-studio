"""One panel: channel, text, date and time, one button."""

from datetime import timedelta

from django.urls import reverse
from django.utils import timezone

from apps.composer.models import PlatformPost
from apps.social_accounts.models import SocialAccount

from .test_account_scope import AccountScopeTestsBase


class QuickPostTests(AccountScopeTestsBase):
    def setUp(self):
        super().setUp()
        self.threads = self._account("threads", "th")
        self.bluesky = self._account("bluesky", "bs")
        self.url = reverse("composer:quick_post", args=[self.workspace.id])
        self.date = (timezone.now() + timedelta(days=3)).date().isoformat()

    def _account(self, platform, platform_id):
        return SocialAccount.objects.create(
            workspace=self.workspace,
            platform=platform,
            account_platform_id=platform_id,
            account_name=platform,
            connection_status="connected",
        )

    def _send(self, accounts, **extra):
        data = {"account": [str(a.id) for a in accounts], "caption": "Lunch", "date": self.date, "time": "09:00"}
        return self.client.post(self.url, data | extra)

    def _quick_rows(self):
        return PlatformPost.objects.filter(post__caption="Lunch")

    def test_one_submit_schedules_the_post(self):
        response = self._send([self.threads])

        self.assertEqual(response.status_code, 302)
        row = self._quick_rows().get()
        self.assertEqual(row.status, "scheduled")
        self.assertEqual(row.scheduled_at.strftime("%H:%M"), "09:00")

    def test_a_risky_post_asks_first(self):
        warned = self._send([self.threads, self.bluesky])
        self.assertContains(warned, "same text is going to 2 accounts")
        self.assertFalse(self._quick_rows().exists())

        self._send([self.threads, self.bluesky], safety_ack=warned.context["warnings_key"])

        self.assertEqual(self._quick_rows().count(), 2)

    def test_it_refuses_what_could_never_publish(self):
        response = self._send([self.youtube], date="2001-01-01")

        self.assertContains(response, "needs media")
        self.assertContains(response, "must be in the future")
        self.assertFalse(self._quick_rows().exists())
