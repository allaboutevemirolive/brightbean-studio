"""CSV import: the media_url column attaches files, and a row can name its account."""

from unittest.mock import patch

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import override_settings
from django.urls import reverse

from apps.composer.models import PlatformPost, Post
from apps.composer.tasks import attach_imported_media
from apps.media_library.remote import RemoteMediaError, download_media
from apps.notifications.models import Notification
from apps.social_accounts.models import SocialAccount

from .test_account_scope import AccountScopeTestsBase

PNG = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x06\x00\x00\x00\x1f\x15\xc4\x89"
    b"\x00\x00\x00\rIDATx\x9cc\xf8\xcf\xc0\xf0\x1f\x00\x05\x00\x01\xff\x89\x99=\x1d\x00\x00\x00\x00IEND\xaeB`\x82"
)


@override_settings(STORAGE_BACKEND="local")
class CsvImportTests(AccountScopeTestsBase):
    def setUp(self):
        super().setUp()
        self.first = self._threads("th-1", "Shop", "shop")
        self.second = self._threads("th-2", "Founder", "founder")

    def _threads(self, platform_id, name, handle):
        return SocialAccount.objects.create(
            workspace=self.workspace,
            platform="threads",
            account_platform_id=platform_id,
            account_name=name,
            account_handle=handle,
            connection_status=SocialAccount.ConnectionStatus.CONNECTED,
        )

    def _import(self, **cells):
        session = self.client.session
        row = {"caption": "From the CSV", "date": "2026-12-20", "time": "10:00"} | cells
        session[f"csv_import_{self.workspace.id}"] = {"rows": [list(row.values())]}
        session[f"csv_mapping_{self.workspace.id}"] = {field: index for index, field in enumerate(row)}
        session.save()
        return self.client.post(reverse("composer:csv_confirm_import", kwargs={"workspace_id": self.workspace.id}))

    def _rows(self):
        return PlatformPost.objects.filter(post__caption="From the CSV")

    def _targets(self):
        return set(self._rows().values_list("social_account__account_handle", flat=True))

    def test_a_platform_alone_means_every_account_on_it(self):
        self._import(platforms="threads")
        self.assertEqual(self._targets(), {"shop", "founder"})

    def test_a_row_can_name_one_account(self):
        self._import(platforms="threads", account="@Founder")
        self.assertEqual(self._targets(), {"founder"})

    def test_a_misspelt_account_skips_the_row(self):
        response = self._import(platforms="threads", account="fonder")
        self.assertFalse(Post.objects.filter(caption="From the CSV").exists())
        self.assertContains(response, "row skipped")

    @patch("apps.composer.views.attach_imported_media")
    def test_a_row_with_media_waits_as_a_draft(self, task):
        self._import(platforms="threads", account="shop", media_url="https://example.com/a.png")

        row = self._rows().get()
        self.assertEqual(row.status, PlatformPost.Status.DRAFT)
        post_id, urls, waiting, _user = task.call_args.args
        self.assertEqual((post_id, urls, waiting), (str(row.post_id), ["https://example.com/a.png"], [str(row.id)]))

    @patch("apps.media_library.tasks.process_media_asset")
    @patch("apps.media_library.remote.download_media")
    def test_the_media_is_attached_and_the_row_scheduled(self, download, _process):
        download.return_value = SimpleUploadedFile("a.png", PNG)
        post = Post.objects.create(workspace=self.workspace, caption="with media")
        row = PlatformPost.objects.create(post=post, social_account=self.first)

        attach_imported_media.now(str(post.id), ["https://example.com/a.png"], [str(row.id)], str(self.user.id))

        row.refresh_from_db()
        self.assertEqual(row.status, PlatformPost.Status.SCHEDULED)
        self.assertEqual(post.media_attachments.count(), 1)

    @patch("apps.media_library.remote.download_media", side_effect=RemoteMediaError("The server answered HTTP 404."))
    def test_a_failed_download_keeps_the_draft_and_says_why(self, _download):
        post = Post.objects.create(workspace=self.workspace, caption="with media")
        row = PlatformPost.objects.create(post=post, social_account=self.first)

        attach_imported_media.now(str(post.id), ["https://example.com/a.png"], [str(row.id)], str(self.user.id))

        row.refresh_from_db()
        self.assertEqual(row.status, PlatformPost.Status.DRAFT)
        self.assertIn("HTTP 404", Notification.objects.get(user=self.user).body)

    def test_private_addresses_are_refused(self):
        for url in ("http://127.0.0.1/a.png", "http://169.254.169.254/latest/meta-data", "file:///etc/passwd"):
            with self.assertRaises(RemoteMediaError):
                download_media(url)
