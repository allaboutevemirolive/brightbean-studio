"""A deleted post can be put back."""

from datetime import timedelta

from django.urls import reverse
from django.utils import timezone

from apps.analytics.models import PostInsightsSnapshot
from apps.composer.models import PlatformPost, Post, PostMedia, TrashedPost
from apps.composer.trash import RestoreError, purge_expired, restore, trash_platform_posts, trash_post
from apps.media_library.models import MediaAsset
from apps.media_library.services import _json_referenced_asset_ids
from apps.social_accounts.models import SocialAccount

from .test_account_scope import AccountScopeTestsBase


class TrashTests(AccountScopeTestsBase):
    def setUp(self):
        super().setUp()
        self.threads = SocialAccount.objects.create(
            workspace=self.workspace, platform="threads", account_platform_id="th", account_name="Brand"
        )
        self.bluesky = SocialAccount.objects.create(
            workspace=self.workspace, platform="bluesky", account_platform_id="bs", account_name="Sky"
        )
        self.asset = MediaAsset.objects.create(
            organization=self.org, workspace=self.workspace, filename="a.png", file="a.png", media_type="image"
        )
        self.doomed = Post.objects.create(workspace=self.workspace, author=self.user, caption="bring me back")
        # Django clears ``doomed.pk`` when the object is deleted.
        self.post_pk = self.doomed.pk
        PostMedia.objects.create(post=self.doomed, media_asset=self.asset)
        later = timezone.now() + timedelta(days=2)
        self.scheduled = PlatformPost.objects.create(
            post=self.doomed, social_account=self.threads, status="scheduled", scheduled_at=later
        )
        self.published = PlatformPost.objects.create(
            post=self.doomed, social_account=self.bluesky, status="published", published_at=timezone.now()
        )
        PostInsightsSnapshot.objects.create(
            platform_post=self.published, metric_key="views", date=timezone.localdate(), value=7
        )

    def test_delete_then_restore_brings_everything_back(self):
        item = trash_post(self.doomed, user=self.user)
        self.assertFalse(Post.objects.filter(pk=self.post_pk).exists())

        restore(item)

        self.assertEqual(Post.objects.get(pk=self.post_pk).caption, "bring me back")
        self.assertEqual(PostMedia.objects.filter(post_id=self.post_pk).count(), 1)
        self.assertEqual(PostInsightsSnapshot.objects.get(platform_post_id=self.published.pk).value, 7)
        self.assertEqual(PlatformPost.objects.get(pk=self.published.pk).status, "published")
        # It was scheduled; restoring must not send it.
        self.assertEqual(PlatformPost.objects.get(pk=self.scheduled.pk).status, "draft")
        self.assertFalse(TrashedPost.objects.exists())

    def test_one_channel_can_be_removed_and_restored(self):
        item = trash_platform_posts(self.doomed, [self.scheduled], user=self.user)
        self.assertFalse(item.whole_post)
        self.assertEqual(list(self.doomed.platform_posts.all()), [self.published])

        restore(item)

        self.assertEqual(self.doomed.platform_posts.count(), 2)

    def test_channels_of_a_deleted_post_wait_for_the_post(self):
        channel = trash_platform_posts(self.doomed, [self.scheduled], user=self.user)
        trash_post(self.doomed, user=self.user)

        with self.assertRaisesMessage(RestoreError, "Restore the post itself first"):
            restore(channel)

    def test_a_channel_whose_account_is_gone_is_left_out(self):
        item = trash_post(self.doomed, user=self.user)
        self.threads.delete()

        restore(item)

        self.assertEqual(
            list(PlatformPost.objects.filter(post_id=self.post_pk).values_list("pk", flat=True)),
            [self.published.pk],
        )

    def test_the_media_sweep_keeps_what_trash_needs(self):
        trash_post(self.doomed, user=self.user)

        self.assertIn(self.asset.pk, _json_referenced_asset_ids())

    def test_trash_is_emptied_after_thirty_days(self):
        item = trash_post(self.doomed, user=self.user)
        self.assertEqual(purge_expired(), 0)
        TrashedPost.objects.filter(pk=item.pk).update(deleted_at=timezone.now() - timedelta(days=31))

        self.assertEqual(purge_expired(), 1)

    def test_delete_and_restore_from_the_pages(self):
        url = reverse("composer:post_delete", args=[self.workspace.id, self.doomed.id])
        self.assertEqual(self.client.post(url).status_code, 204)

        trash = self.client.get(reverse("composer:trash", args=[self.workspace.id]))
        self.assertContains(trash, "bring me back")

        item = TrashedPost.objects.get()
        self.client.post(reverse("composer:trash_restore", args=[self.workspace.id, item.id]))
        self.assertTrue(Post.objects.filter(pk=self.post_pk).exists())

    def test_bulk_delete_goes_to_trash(self):
        url = reverse("calendar:bulk_platform_action", args=[self.workspace.id])
        self.client.post(url, {"action": "delete", "platform_post_ids": [str(self.scheduled.id)]})

        self.assertEqual(TrashedPost.objects.get().post_id, self.post_pk)
