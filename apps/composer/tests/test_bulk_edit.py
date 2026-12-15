"""Replacing days of posts without server access."""

import csv
import io
from datetime import timedelta

from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse
from django.utils import timezone

from apps.composer.models import PlatformPost, Post, TrashedPost
from apps.social_accounts.models import SocialAccount

from .test_account_scope import AccountScopeTestsBase


class BulkEditTests(AccountScopeTestsBase):
    def setUp(self):
        super().setUp()
        self.threads = SocialAccount.objects.create(
            workspace=self.workspace,
            platform="threads",
            account_platform_id="th",
            account_name="Brand",
            connection_status="connected",
        )
        self.day = (timezone.now() + timedelta(days=5)).replace(hour=1, minute=0, second=0, microsecond=0)
        self.first = self._scheduled("=first", self.day)
        self.second = self._scheduled("second", self.day + timedelta(hours=2))
        self.page = reverse("composer:bulk_edit", args=[self.workspace.id])
        self.apply = reverse("composer:bulk_edit_apply", args=[self.workspace.id])

    def _scheduled(self, caption, when):
        post = Post.objects.create(workspace=self.workspace, author=self.user, caption=caption, scheduled_at=when)
        return PlatformPost.objects.create(
            post=post, social_account=self.threads, status="scheduled", scheduled_at=when
        )

    def _download(self):
        url = reverse("composer:bulk_edit_download", args=[self.workspace.id])
        day = timezone.localtime(self.day, timezone.get_default_timezone()).date()
        response = self.client.get(url, {"since": day - timedelta(days=1), "until": day + timedelta(days=1)})
        return {row["id"]: row for row in csv.DictReader(io.StringIO(response.content.decode()))}

    def _upload(self, rows):
        out = io.StringIO()
        writer = csv.DictWriter(out, fieldnames=list(next(iter(rows.values()))))
        writer.writeheader()
        writer.writerows(rows.values())
        return self.client.post(self.page, {"csv_file": SimpleUploadedFile("e.csv", out.getvalue().encode())})

    def test_an_untouched_download_changes_nothing(self):
        response = self._upload(self._download())

        self.assertContains(response, "0 posts would change")

    def test_captions_times_and_deletes_are_previewed_then_applied(self):
        rows = self._download()
        rows[str(self.first.pk)] |= {"caption": "replaced", "time": "23:45"}
        rows[str(self.second.pk)] |= {"action": "delete"}
        second_post = self.second.post_id

        preview = self._upload(rows)

        self.assertContains(preview, "2 posts would change")
        self.first.refresh_from_db()
        self.assertEqual(self.first.effective_caption, "=first")

        self.client.post(self.apply)

        self.first.refresh_from_db()
        self.assertEqual(self.first.effective_caption, "replaced")
        self.assertEqual(self.first.scheduled_at.strftime("%H:%M"), "23:45")
        self.assertEqual(TrashedPost.objects.get().post_id, second_post)

    def test_one_bad_row_changes_nothing(self):
        rows = self._download()
        rows[str(self.first.pk)] |= {"caption": "fine"}
        rows[str(self.second.pk)] |= {"date": "2001-01-01"}

        preview = self._upload(rows)
        self.assertContains(preview, "that time has passed")
        self.client.post(self.apply)

        self.first.refresh_from_db()
        self.assertEqual(self.first.effective_caption, "=first")

    def test_move_a_whole_day(self):
        source = self.day.astimezone(timezone.get_default_timezone()).date()

        self.client.post(self.page, {"source": source, "target": source + timedelta(days=1)})
        self.client.post(self.apply)

        for row in (self.first, self.second):
            old = row.scheduled_at
            row.refresh_from_db()
            self.assertEqual(row.scheduled_at, old + timedelta(days=1))
