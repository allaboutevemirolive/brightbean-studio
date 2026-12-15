"""Sidebar navigation: badges, channel filtering, and what moved where."""

from datetime import timedelta

from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from apps.accounts.models import User
from apps.composer.models import PlatformPost, Post
from apps.members.models import OrgMembership, WorkspaceMembership
from apps.notifications.models import Notification
from apps.organizations.models import Organization
from apps.social_accounts.models import SocialAccount
from apps.workspaces.models import Workspace


class SidebarTestCase(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(
            email="owner@example.com",
            password="testpass123",
            tos_accepted_at=timezone.now(),
        )
        self.org = Organization.objects.create(name="Org")
        OrgMembership.objects.create(user=self.user, organization=self.org, org_role=OrgMembership.OrgRole.OWNER)
        self.ws = Workspace.objects.create(organization=self.org, name="WS", timezone="Europe/Berlin")
        WorkspaceMembership.objects.create(
            user=self.user, workspace=self.ws, workspace_role=WorkspaceMembership.WorkspaceRole.OWNER
        )
        self.client.force_login(self.user)
        self.publish_url = reverse("calendar:calendar", kwargs={"workspace_id": self.ws.id})

    def account(self, name, platform="bluesky", status=SocialAccount.ConnectionStatus.CONNECTED):
        return SocialAccount.objects.create(
            workspace=self.ws,
            platform=platform,
            account_platform_id=name,
            account_name=name,
            connection_status=status,
        )

    def post(self, account, status, caption="Hello"):
        post = Post.objects.create(workspace=self.ws, author=self.user, caption=caption)
        return PlatformPost.objects.create(
            post=post,
            social_account=account,
            status=status,
            scheduled_at=timezone.now() + timedelta(days=1),
        )


class ChannelRowTests(SidebarTestCase):
    def test_channel_links_to_publish_filtered_by_that_channel(self):
        account = self.account("Sky")
        resp = self.client.get(self.publish_url)
        self.assertContains(resp, f'href="{self.publish_url}?channel={account.id}"')

    def test_selected_channel_is_marked_and_passed_to_the_page(self):
        account = self.account("Sky")
        resp = self.client.get(self.publish_url, {"channel": str(account.id)})
        self.assertEqual(resp.context["sidebar_selected_channels"], [str(account.id)])
        self.assertEqual(resp.context["selected_channels"], [str(account.id)])

    def test_malformed_channel_is_ignored(self):
        self.account("Sky")
        resp = self.client.get(self.publish_url, {"channel": "'); alert(1)//"})
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.context["selected_channels"], [])

    def test_period_navigation_keeps_the_channel(self):
        account = self.account("Sky")
        resp = self.client.get(self.publish_url, {"mode": "calendar", "date": "2026-03-15", "channel": str(account.id)})
        self.assertContains(resp, f"date=2026-02-01&amp;channel={account.id}")

    def test_view_param_cannot_reach_the_link_expressions(self):
        # Alpine evaluates attribute expressions after HTML-unescaping them, so
        # request values must stay in data attributes, never inside :href.
        resp = self.client.get(self.publish_url, {"mode": "calendar", "view": "');alert(1)//"})
        self.assertNotContains(resp, ":href=\"withChannels('")

    def test_channel_with_no_posts_can_still_be_unticked_in_list_mode(self):
        account = self.account("Quiet")
        resp = self.client.get(self.publish_url, {"mode": "list", "channel": str(account.id)})
        self.assertIn(account, resp.context["channels_with_posts"])

    def test_broken_channel_links_to_the_accounts_page(self):
        account = self.account("Broken", platform="facebook", status=SocialAccount.ConnectionStatus.ERROR)
        resp = self.client.get(self.publish_url)
        accounts_url = reverse("social_accounts:list", kwargs={"workspace_id": self.ws.id})
        self.assertContains(resp, f'href="{accounts_url}"')
        self.assertContains(resp, 'title="Fix Broken"')
        self.assertContains(resp, f'href="{self.publish_url}?channel={account.id}"')

    def test_one_connect_row_once_something_is_connected(self):
        self.account("Sky")
        resp = self.client.get(self.publish_url)
        self.assertContains(resp, "sidebar-connect-row")
        self.assertNotContains(resp, '<div class="sidebar-connect-channels"')

    def test_suggestions_while_nothing_is_connected(self):
        resp = self.client.get(self.publish_url)
        self.assertContains(resp, '<div class="sidebar-connect-channels"')
        self.assertNotContains(resp, "sidebar-connect-row")


class BadgeTests(SidebarTestCase):
    def test_recent_failures_are_counted_and_link_to_sent(self):
        account = self.account("Sky")
        self.post(account, PlatformPost.Status.FAILED)
        resp = self.client.get(self.publish_url)
        self.assertEqual(resp.context["sidebar_failed_count"], 1)
        self.assertContains(resp, f'href="{self.publish_url}?mode=list&tab=sent"')

    def test_current_page_keeps_its_dot_for_the_collapsed_rail(self):
        account = self.account("Sky")
        self.post(account, PlatformPost.Status.FAILED)
        resp = self.client.get(self.publish_url)
        self.assertContains(resp, 'class="sidebar-nav-item has-dot has-dot-alert active" aria-current="page"')

    def test_old_failures_drop_off(self):
        account = self.account("Sky")
        failed = self.post(account, PlatformPost.Status.FAILED)
        PlatformPost.objects.filter(pk=failed.pk).update(updated_at=timezone.now() - timedelta(days=15))
        resp = self.client.get(self.publish_url)
        self.assertEqual(resp.context["sidebar_failed_count"], 0)

    def test_posts_waiting_for_approval_link_to_approvals(self):
        account = self.account("Sky")
        self.post(account, PlatformPost.Status.PENDING_REVIEW)
        resp = self.client.get(self.publish_url)
        self.assertContains(resp, "1 to review")
        self.assertContains(resp, f'href="{self.publish_url}?mode=list&tab=approvals"')

    def test_unread_notifications_are_counted(self):
        Notification.objects.create(user=self.user, event_type="post_failed", title="Nope", body="")
        resp = self.client.get(self.publish_url)
        self.assertContains(resp, 'class="sidebar-nav-item has-dot" title="Notifications"')


class PublishToolsTests(SidebarTestCase):
    def test_quick_post_bulk_edit_and_trash_stay_reachable(self):
        resp = self.client.get(self.publish_url, {"mode": "list"})
        for name in ("composer:quick_post", "composer:bulk_edit", "composer:trash"):
            self.assertContains(resp, f'href="{reverse(name, args=[self.ws.id])}"')
        self.assertNotContains(resp, 'class="publish-tab" href=')

    def test_mode_switch_keeps_the_channel_in_the_address(self):
        account = self.account("Sky")
        for mode in ("list", "calendar"):
            resp = self.client.get(
                self.publish_url,
                {"mode": mode, "_switch_mode": "1", "channel": str(account.id)},
                HTTP_HX_REQUEST="true",
            )
            self.assertEqual(resp["HX-Push-Url"], f"{self.publish_url}?mode={mode}&channel={account.id}")
