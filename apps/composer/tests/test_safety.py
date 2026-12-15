"""Warnings about posting patterns that get an account flagged."""

from datetime import timedelta

from django.urls import reverse
from django.utils import timezone

from apps.composer.models import PlatformPost, Post
from apps.composer.safety import daily_limit, nearly_same, schedule_warnings, stop_account
from apps.social_accounts.models import SocialAccount

from .test_account_scope import AccountScopeTestsBase


class SafetyTests(AccountScopeTestsBase):
    def setUp(self):
        super().setUp()
        self.threads = self._account("threads", "th", "Brand")
        self.facebook = self._account("facebook", "fb", "Page")
        # A day well clear of "now", at 01:00 UTC.
        self.day = (timezone.now() + timedelta(days=30)).replace(hour=1, minute=0, second=0, microsecond=0)

    def _account(self, platform, platform_id, name):
        return SocialAccount.objects.create(
            workspace=self.workspace,
            platform=platform,
            account_platform_id=platform_id,
            account_name=name,
            connection_status="connected",
        )

    def _scheduled(self, account, caption, when):
        post = Post.objects.create(workspace=self.workspace, caption=caption, scheduled_at=when)
        return PlatformPost.objects.create(post=post, social_account=account, status="scheduled", scheduled_at=when)

    def _busy_day(self):
        topics = ["coffee", "parking", "hiring", "a holiday", "our new menu", "the weather", "a sale", "stock"]
        for hour, topic in enumerate(topics):
            self._scheduled(self.threads, f"A note about {topic}", self.day + timedelta(hours=hour))

    def _save(self, **extra):
        local = self.day.astimezone(timezone.get_default_timezone()) + timedelta(hours=10)
        data = {
            "action": "schedule",
            "caption": "Something entirely different today",
            "scheduled_date": local.strftime("%Y-%m-%d"),
            "scheduled_time": local.strftime("%H:%M"),
            "selected_accounts": str(self.threads.id),
            "safety_check": "1",
        } | extra
        url = reverse("composer:save_post", kwargs={"workspace_id": self.workspace.id})
        return self.client.post(url, data, HTTP_HX_REQUEST="true")

    def test_a_new_account_gets_the_lower_limit(self):
        self.assertEqual(daily_limit(self.threads), 5)
        SocialAccount.objects.filter(pk=self.threads.pk).update(connected_at=timezone.now() - timedelta(days=90))
        self.threads.refresh_from_db()
        self.assertEqual(daily_limit(self.threads), 20)
        self.threads.daily_post_limit_override = 2
        self.assertEqual(daily_limit(self.threads), 2)

    def test_scheduling_a_ninth_post_warns_before_saving(self):
        self._busy_day()

        response = self._save()

        self.assertEqual(response.status_code, 409)
        self.assertIn("would have 9 posts", response.json()["warnings"][0])
        self.assertFalse(Post.objects.filter(caption="Something entirely different today").exists())

    def test_going_ahead_anyway_saves(self):
        self._busy_day()

        response = self._save(safety_ack="1")

        self.assertEqual(response.status_code, 204)
        self.assertTrue(Post.objects.filter(caption="Something entirely different today").exists())

    def test_the_same_text_to_two_accounts_warns(self):
        warnings = schedule_warnings(
            self.workspace,
            [(self.threads, "Raya sale starts now!"), (self.facebook, "Raya sale starts now")],
            self.day,
        )
        self.assertIn("same text is going to 2 accounts", warnings[0])

    def test_repeating_an_earlier_post_warns(self):
        self._scheduled(self.facebook, "Raya sale starts now, see https://a.test/1", self.day - timedelta(days=2))

        warnings = schedule_warnings(
            self.workspace, [(self.threads, "Raya sale starts now, see https://a.test/2")], self.day
        )

        self.assertIn("Nearly the same text", warnings[0])

    def test_different_posts_are_not_called_the_same(self):
        self.assertFalse(nearly_same("Lunch menu for Monday", "Parking is full today"))
        self.assertFalse(nearly_same("", ""))

    def test_stop_moves_scheduled_posts_to_drafts_and_keeps_their_time(self):
        row = self._scheduled(self.threads, "later", self.day)
        other = self._scheduled(self.facebook, "stays", self.day)

        self.assertEqual(stop_account(self.threads), 1)

        row.refresh_from_db()
        other.refresh_from_db()
        self.assertEqual((row.status, row.scheduled_at), ("draft", self.day))
        self.assertEqual(other.status, "scheduled")

    def test_api_clients_are_held_to_the_limit_on_that_date(self):
        from ninja.errors import HttpError

        from apps.api.limits import check_platform_quota

        self._busy_day()

        with self.assertRaisesMessage(HttpError, "tier=daily_limit:threads limit=5"):
            check_platform_quota(self.threads, self.day)
        check_platform_quota(self.threads, self.day + timedelta(days=1))
