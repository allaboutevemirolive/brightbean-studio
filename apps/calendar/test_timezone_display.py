"""Times on screen are workspace times, not UTC.

The Sent and list views printed UTC under a filter reading "Kuala_Lumpur
(workspace)": a post that went out at 18:00 Malaysia time showed 10:00.
"""

from datetime import UTC, datetime

from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from apps.accounts.models import User
from apps.composer.models import PlatformPost, Post
from apps.members.models import OrgMembership, WorkspaceMembership
from apps.organizations.models import Organization
from apps.social_accounts.models import SocialAccount
from apps.workspaces.models import Workspace


class WorkspaceClockTests(TestCase):
    def setUp(self):
        self.org = Organization.objects.create(name="Clock Org", default_timezone="Asia/Kuala_Lumpur")
        self.workspace = Workspace.objects.create(organization=self.org, name="Clock WS")
        self.user = User.objects.create_user(
            email="clock@example.com", password="testpass123", tos_accepted_at=timezone.now()
        )
        WorkspaceMembership.objects.filter(user=self.user).delete()
        OrgMembership.objects.filter(user=self.user).delete()
        OrgMembership.objects.create(user=self.user, organization=self.org, org_role="owner")
        WorkspaceMembership.objects.create(user=self.user, workspace=self.workspace, workspace_role="owner")
        self.account = SocialAccount.objects.create(
            workspace=self.workspace,
            platform="bluesky",
            account_platform_id="did:plc:clock",
            account_name="clock",
            connection_status="connected",
        )
        self.client.force_login(self.user)

    def _post(self, status, when, **extra):
        post = Post.objects.create(workspace=self.workspace, caption="hello", scheduled_at=when)
        PlatformPost.objects.create(
            post=post, social_account=self.account, status=status, scheduled_at=when, **extra
        )
        return post

    def _get(self, name, **query):
        url = reverse(f"calendar:{name}", kwargs={"workspace_id": self.workspace.id})
        return self.client.get(url, query, HTTP_HX_REQUEST="true")

    def test_sent_tab_shows_the_time_it_went_out_in_workspace_time(self):
        went_out = datetime(2026, 12, 4, 10, 0, tzinfo=UTC)
        self._post("published", went_out, published_at=went_out)

        body = self._get("publish_tab_sent").content.decode()

        self.assertIn(">18:00<", body)
        self.assertNotIn(">10:00<", body)

    def test_sent_tab_honours_the_display_zone_override(self):
        went_out = datetime(2026, 12, 4, 10, 0, tzinfo=UTC)
        self._post("published", went_out, published_at=went_out)

        body = self._get("publish_tab_sent", tz="Asia/Tokyo").content.decode()

        self.assertIn(">19:00<", body)

    def test_list_view_shows_workspace_time(self):
        self._post("scheduled", datetime(2026, 12, 4, 10, 0, tzinfo=UTC))

        body = self._get("calendar", mode="calendar", view="list").content.decode()

        self.assertIn(">18:00<", body)
        self.assertNotIn(">10:00<", body)

    def test_queue_groups_a_post_under_its_workspace_date(self):
        # 23:00 UTC on the 4th is 07:00 on the 5th in Kuala Lumpur.
        self._post("scheduled", datetime(2026, 12, 4, 23, 0, tzinfo=UTC))

        body = self._get("publish_tab_queue").content.decode()

        self.assertIn("5 December", body)
        self.assertNotIn("4 December", body)

    def test_the_zone_does_not_leak_into_the_next_request(self):
        self._post("scheduled", datetime(2026, 12, 4, 10, 0, tzinfo=UTC))
        self._get("publish_tab_queue")

        self.assertEqual(timezone.get_current_timezone_name(), "UTC")
