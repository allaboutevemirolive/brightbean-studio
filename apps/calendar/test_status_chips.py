"""Publish calendar header: status chips double as the legend and the status filter."""

from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from apps.accounts.models import User
from apps.composer.models import PlatformPost, Post
from apps.members.models import OrgMembership, WorkspaceMembership
from apps.organizations.models import Organization
from apps.social_accounts.models import SocialAccount
from apps.workspaces.models import Workspace


class StatusChipTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(
            email="owner@example.com", password="testpass123", tos_accepted_at=timezone.now()
        )
        self.org = Organization.objects.create(name="Org")
        OrgMembership.objects.create(user=self.user, organization=self.org, org_role=OrgMembership.OrgRole.OWNER)
        self.ws = Workspace.objects.create(organization=self.org, name="WS", timezone="UTC")
        WorkspaceMembership.objects.create(
            user=self.user, workspace=self.ws, workspace_role=WorkspaceMembership.WorkspaceRole.OWNER
        )
        self.client.force_login(self.user)
        self.url = reverse("calendar:calendar", kwargs={"workspace_id": self.ws.id})
        self.account = SocialAccount.objects.create(
            workspace=self.ws,
            platform="bluesky",
            account_platform_id="a",
            account_name="Sky",
            connection_status=SocialAccount.ConnectionStatus.CONNECTED,
        )

    def post(self, status, caption):
        post = Post.objects.create(workspace=self.ws, author=self.user, caption=caption)
        return PlatformPost.objects.create(
            post=post, social_account=self.account, status=status, scheduled_at=timezone.now()
        )

    def test_header_has_chips_and_no_footer_legend(self):
        resp = self.client.get(self.url, {"mode": "calendar", "view": "month"})
        self.assertContains(resp, 'aria-label="Show posts by status"')
        for label in ("Draft", "Pending review", "Approved", "Scheduled", "Publishing", "Published", "Failed"):
            self.assertContains(resp, f"label: '{label}'")
        self.assertNotContains(resp, "Times shown in")
        self.assertNotContains(resp, "Status legend")

    def test_timezone_control_lives_in_the_toolbar(self):
        resp = self.client.get(self.url, {"mode": "calendar", "view": "month"})
        html = resp.content.decode()
        self.assertLess(html.index("calendarFilters.tz"), html.index('aria-label="Show posts by status"'))

    def test_page_passes_every_status_so_chips_can_mean_all_except(self):
        resp = self.client.get(self.url, {"mode": "calendar", "view": "month"})
        values = resp.context["status_values"]
        for status in ("draft", "pending_review", "pending_client", "published", "failed", "on_hold"):
            self.assertIn(status, values)

    def test_several_statuses_filter_the_grid(self):
        self.post("failed", "Broke")
        self.post("scheduled", "Fine")
        resp = self.client.get(
            self.url, {"mode": "calendar", "view": "month", "status": ["scheduled", "draft"]}
        )
        grid = resp.content.decode()
        self.assertIn("Fine", grid)
        self.assertNotIn("Broke", grid)
