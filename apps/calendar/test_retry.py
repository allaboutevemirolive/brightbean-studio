"""The Retry button on a failed post."""

from unittest.mock import patch

from django.urls import reverse
from django.utils import timezone

from apps.composer.models import PlatformPost, Post

from .test_bulk_actions import BulkActionBase


class RetryTests(BulkActionBase):
    def setUp(self):
        super().setUp()
        post = Post.objects.create(workspace=self.workspace, author=self.owner, caption="try me")
        self.row = PlatformPost.objects.create(
            post=post,
            social_account=self.account,
            status="failed",
            retry_count=3,
            publish_error="Publishing failed.",
            first_attempted_at=timezone.now(),
        )
        self.url = reverse("calendar:retry_platform_post", kwargs={"workspace_id": self.workspace.id})

    def _retry(self, user, found=None):
        self.client.force_login(user)
        with patch("apps.publisher.engine.PublishEngine._find_earlier_attempt", return_value=found):
            response = self.client.post(self.url, {"platform_post_id": str(self.row.id)})
        self.row.refresh_from_db()
        return response

    def test_retry_puts_the_post_back_in_the_queue_now(self):
        response = self._retry(self.owner)

        self.assertEqual(response.status_code, 204)
        self.assertEqual((self.row.status, self.row.retry_count, self.row.publish_error), ("scheduled", 0, ""))
        self.assertLessEqual(self.row.scheduled_at, timezone.now())

    def test_a_post_that_did_go_out_is_marked_published_instead(self):
        self._retry(self.owner, found="at://post/1")

        self.assertEqual((self.row.status, self.row.platform_post_id), ("published", "at://post/1"))

    def test_retry_needs_publish_permission(self):
        response = self._retry(self.contributor)

        self.assertEqual(response.status_code, 403)
        self.assertEqual(self.row.status, "failed")

    def test_the_sent_tab_offers_retry(self):
        self.client.force_login(self.owner)

        url = reverse("calendar:publish_tab_sent", kwargs={"workspace_id": self.workspace.id})
        self.assertContains(self.client.get(url, HTTP_HX_REQUEST="true"), self.url)
