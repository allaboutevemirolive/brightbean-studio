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



class ChannelsNavTests(SidebarTestCase):
    def accounts_url(self):
        return reverse("social_accounts:list", kwargs={"workspace_id": self.ws.id})

    def test_channels_is_one_nav_item_not_a_list_of_rows(self):
        account = self.account("Sky")
        resp = self.client.get(self.publish_url)
        self.assertContains(resp, f'href="{self.accounts_url()}"')
        self.assertContains(resp, 'title="Channels"')
        # The old per-channel rows and "Connect channel" row are gone.
        self.assertNotContains(resp, f'href="{self.publish_url}?channel={account.id}"')
        self.assertNotContains(resp, 'class="sidebar-nav-item sidebar-connect-row"')
        self.assertNotContains(resp, '<div class="sidebar-connect-channels"')

    def test_broken_channels_show_as_a_count_on_the_item(self):
        self.account("Broken", platform="facebook", status=SocialAccount.ConnectionStatus.ERROR)
        self.account("Sky")
        resp = self.client.get(self.publish_url)
        self.assertContains(resp, 'class="mb-1 sidebar-nav-item has-dot has-dot-alert" title="Channels"')
        self.assertContains(resp, 'sidebar-badge sidebar-badge-alert" title="1 channel needs attention">1</span>')

    def test_healthy_channels_leave_the_item_quiet(self):
        self.account("Sky")
        resp = self.client.get(self.publish_url)
        self.assertContains(resp, 'class="mb-1 sidebar-nav-item" title="Channels"')

    def test_notifications_and_settings_left_the_sidebar_bottom(self):
        resp = self.client.get(self.publish_url)
        self.assertNotContains(resp, 'title="Notifications"')
        self.assertNotContains(resp, 'title="Settings"')
        self.assertNotContains(resp, "sidebar-bottom")
        # Both still reachable from the org menu.
        self.assertContains(resp, f'href="{reverse("notifications:list")}"')
        self.assertContains(resp, f'href="{reverse("accounts:settings")}"')


class ChannelsPageTests(SidebarTestCase):
    def setUp(self):
        super().setUp()
        self.url = reverse("social_accounts:list", kwargs={"workspace_id": self.ws.id})

    def test_lists_channels_with_upcoming_posts_and_a_view_posts_link(self):
        account = self.account("Sky")
        self.post(account, PlatformPost.Status.SCHEDULED)
        self.post(account, PlatformPost.Status.SCHEDULED)
        resp = self.client.get(self.url)
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.context["accounts"][0].upcoming_count, 2)
        self.assertContains(resp, "2 upcoming")
        self.assertContains(resp, f'href="{self.publish_url}?channel={account.id}"')

    def test_broken_channel_is_called_out_at_the_top(self):
        self.account("Sky")
        broken = self.account("Broken", platform="facebook", status=SocialAccount.ConnectionStatus.ERROR)
        resp = self.client.get(self.url)
        self.assertEqual(resp.context["attention"], [broken])
        self.assertContains(resp, 'role="alert"')
        self.assertContains(resp, "1 connected, 1 needs attention")

    def test_page_uses_the_main_navigation_with_channels_selected(self):
        resp = self.client.get(self.url)
        self.assertContains(resp, 'title="Channels"')
        self.assertContains(resp, 'aria-current="page"')
        self.assertNotContains(resp, "Workspace Settings")

    def test_offers_platforms_that_are_not_connected_yet(self):
        self.account("Sky", platform="bluesky")
        resp = self.client.get(self.url)
        offered = [platform for platform, _label in resp.context["add_tiles"]]
        self.assertNotIn("bluesky", offered)
        self.assertLessEqual(len(offered), 4)
        self.assertContains(resp, "Add a channel")

    def test_empty_workspace_invites_the_first_connection(self):
        resp = self.client.get(self.url)
        self.assertContains(resp, "No channels connected yet")
        self.assertContains(resp, "Connect channel")

    def test_filter_data_lets_the_page_filter_without_a_request(self):
        self.account("Sky")
        self.account("Broken", platform="facebook", status=SocialAccount.ConnectionStatus.ERROR)
        resp = self.client.get(self.url)
        health = {row["text"]: row["health"] for row in resp.context["filter_data"]}
        self.assertEqual(health, {"broken": "attention", "sky": "connected"})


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

    def test_unread_notifications_are_counted_in_the_org_menu(self):
        Notification.objects.create(user=self.user, event_type="post_failed", title="Nope", body="")
        resp = self.client.get(self.publish_url)
        self.assertEqual(resp.context["unread_notification_count"], 1)
        # Count in the menu, dot on the avatar.
        self.assertContains(resp, "bg-orange-500 ring-2 ring-white")
        self.assertContains(resp, ">1</span>")

    def test_no_dot_when_everything_is_read(self):
        resp = self.client.get(self.publish_url)
        self.assertNotContains(resp, "bg-orange-500 ring-2 ring-white")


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
