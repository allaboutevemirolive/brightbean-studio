"""Home: needs attention, up next, this week, and the first-run checklist."""

from datetime import timedelta

from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from apps.accounts.models import User
from apps.composer.models import PlatformPost, Post
from apps.members.models import OrgMembership, WorkspaceMembership
from apps.organizations.models import Organization
from apps.social_accounts.models import SocialAccount
from apps.workspaces.models import Workspace


class HomeTestCase(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(
            email="owner@example.com", password="testpass123", name="Ada Lovelace", tos_accepted_at=timezone.now()
        )
        self.org = Organization.objects.create(name="Org")
        OrgMembership.objects.create(user=self.user, organization=self.org, org_role=OrgMembership.OrgRole.OWNER)
        self.ws = Workspace.objects.create(organization=self.org, name="WS", timezone="UTC")
        WorkspaceMembership.objects.create(
            user=self.user, workspace=self.ws, workspace_role=WorkspaceMembership.WorkspaceRole.OWNER
        )
        self.client.force_login(self.user)
        self.url = reverse("home:home", kwargs={"workspace_id": self.ws.id})
        self.publish_url = reverse("calendar:calendar", kwargs={"workspace_id": self.ws.id})

    def account(self, name="Sky", status=SocialAccount.ConnectionStatus.CONNECTED, platform="bluesky"):
        return SocialAccount.objects.create(
            workspace=self.ws,
            platform=platform,
            account_platform_id=name,
            account_name=name,
            connection_status=status,
        )

    def post(self, account, status, when=None, caption="Hello"):
        post = Post.objects.create(workspace=self.ws, author=self.user, caption=caption)
        return PlatformPost.objects.create(
            post=post,
            social_account=account,
            status=status,
            scheduled_at=when,
            published_at=when if status == PlatformPost.Status.PUBLISHED else None,
        )


class NavigationTests(HomeTestCase):
    def test_home_sits_above_publish_in_the_sidebar(self):
        self.account()
        resp = self.client.get(self.url)
        html = resp.content.decode()
        self.assertEqual(resp.status_code, 200)
        self.assertLess(html.index('title="Home"'), html.index('title="Publish"'))
        self.assertContains(resp, 'aria-current="page" title="Home"')

    def test_greets_by_first_name(self):
        self.account()
        resp = self.client.get(self.url)
        self.assertRegex(resp.context["greeting"], r"^Good (morning|afternoon|evening), Ada$")


class FirstRunTests(HomeTestCase):
    def test_empty_workspace_shows_only_the_checklist(self):
        resp = self.client.get(self.url)
        self.assertTrue(resp.context["first_run"])
        self.assertContains(resp, "Getting started")
        self.assertNotContains(resp, "Needs attention")
        self.assertNotContains(resp, "Up next")

    def test_floating_checklist_is_not_shown_over_the_inline_one(self):
        resp = self.client.get(self.url)
        self.assertNotContains(resp, 'id="onboarding-checklist"')

    def test_a_connected_channel_ends_first_run(self):
        self.account()
        resp = self.client.get(self.url)
        self.assertFalse(resp.context["first_run"])
        self.assertContains(resp, "Up next")


class NeedsAttentionTests(HomeTestCase):
    def test_all_clear_when_nothing_is_wrong(self):
        self.account()
        resp = self.client.get(self.url)
        self.assertEqual(resp.context["attention"], [])
        self.assertContains(resp, "all caught up")

    def test_failed_posts_link_to_the_sent_tab(self):
        sky = self.account()
        self.post(sky, PlatformPost.Status.FAILED)
        resp = self.client.get(self.url)
        item = resp.context["attention"][0]
        self.assertEqual(item["title"], "1 post failed to publish")
        self.assertEqual(item["url"], f"{self.publish_url}?mode=list&tab=sent")

    def test_old_failures_drop_off(self):
        sky = self.account()
        failed = self.post(sky, PlatformPost.Status.FAILED)
        PlatformPost.objects.filter(pk=failed.pk).update(updated_at=timezone.now() - timedelta(days=15))
        resp = self.client.get(self.url)
        self.assertEqual(resp.context["attention"], [])

    def test_posts_waiting_for_approval_show_for_an_approver(self):
        sky = self.account()
        self.post(sky, PlatformPost.Status.PENDING_REVIEW)
        resp = self.client.get(self.url)
        titles = [item["title"] for item in resp.context["attention"]]
        self.assertIn("1 post waiting for your approval", titles)

    def test_broken_channel_links_to_its_card_on_the_channels_page(self):
        broken = self.account("Broken", status=SocialAccount.ConnectionStatus.ERROR, platform="facebook")
        resp = self.client.get(self.url)
        item = next(i for i in resp.context["attention"] if "Broken" in i["title"])
        self.assertTrue(item["url"].endswith(f"#account-{broken.id}"))
        self.assertEqual(item["action"], "Fix")

    def test_expiring_token_is_worded_as_expiring(self):
        self.account("Sky", status=SocialAccount.ConnectionStatus.TOKEN_EXPIRING)
        resp = self.client.get(self.url)
        self.assertIn("access is about to expire", resp.context["attention"][0]["title"])

    def test_channel_rows_are_capped(self):
        for i in range(5):
            self.account(f"Broken {i}", status=SocialAccount.ConnectionStatus.ERROR, platform="facebook")
        resp = self.client.get(self.url)
        titles = [item["title"] for item in resp.context["attention"]]
        self.assertEqual(len([t for t in titles if "needs reconnecting" in t]), 3)
        self.assertIn("2 more channels need attention", titles)


class PermissionTests(HomeTestCase):
    def test_a_contributor_does_not_see_channel_or_approval_rows(self):
        sky = self.account()
        self.account("Broken", status=SocialAccount.ConnectionStatus.ERROR, platform="facebook")
        self.post(sky, PlatformPost.Status.PENDING_REVIEW)
        other = User.objects.create_user(
            email="contrib@example.com", password="testpass123", tos_accepted_at=timezone.now()
        )
        OrgMembership.objects.create(user=other, organization=self.org, org_role=OrgMembership.OrgRole.MEMBER)
        WorkspaceMembership.objects.create(
            user=other, workspace=self.ws, workspace_role=WorkspaceMembership.WorkspaceRole.CONTRIBUTOR
        )
        self.client.force_login(other)
        resp = self.client.get(self.url)
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.context["attention"], [])


class UpNextTests(HomeTestCase):
    def test_a_week_of_days_with_gaps_called_out(self):
        sky = self.account()
        self.post(sky, PlatformPost.Status.SCHEDULED, timezone.now() + timedelta(days=1, hours=1), caption="Tomorrow post")
        resp = self.client.get(self.url)
        days = resp.context["up_next"]["days"]
        self.assertEqual(len(days), 7)
        self.assertEqual(days[1]["label"], "Tomorrow")
        self.assertEqual(days[1]["entries"][0]["title"], "Tomorrow post")
        self.assertTrue(days[0]["empty"])
        self.assertContains(resp, "Nothing scheduled")

    def test_crowded_days_show_two_posts_and_a_count(self):
        sky = self.account()
        for hour in range(1, 6):
            self.post(sky, PlatformPost.Status.SCHEDULED, timezone.now() + timedelta(days=2, hours=hour))
        days = self.client.get(self.url).context["up_next"]["days"]
        busy = next(d for d in days if d["more"])
        self.assertEqual(len(busy["entries"]), 2)
        self.assertEqual(busy["more"], 3)

    def test_channels_with_nothing_queued_are_listed(self):
        self.account("Quiet")
        busy = self.account("Busy")
        self.post(busy, PlatformPost.Status.SCHEDULED, timezone.now() + timedelta(days=1))
        up_next = self.client.get(self.url).context["up_next"]
        self.assertEqual(up_next["quiet_channels"], ["Quiet"])

    def test_posts_beyond_the_week_are_left_out(self):
        sky = self.account()
        self.post(sky, PlatformPost.Status.SCHEDULED, timezone.now() + timedelta(days=9))
        days = self.client.get(self.url).context["up_next"]["days"]
        self.assertTrue(all(d["empty"] for d in days))


class ThisWeekTests(HomeTestCase):
    def test_counts_posts_not_platform_rows(self):
        sky = self.account("Sky")
        other = self.account("Other", platform="mastodon")
        scheduled = self.post(sky, PlatformPost.Status.SCHEDULED, timezone.now() + timedelta(days=1))
        PlatformPost.objects.create(
            post=scheduled.post, social_account=other, status=PlatformPost.Status.SCHEDULED, scheduled_at=scheduled.scheduled_at
        )
        self.post(sky, PlatformPost.Status.DRAFT)
        self.post(sky, PlatformPost.Status.PUBLISHED, timezone.now())
        tiles = {t["label"]: t["value"] for t in self.client.get(self.url).context["week"]}
        self.assertEqual(tiles, {"Published": 1, "Scheduled": 1, "In review": 0, "Drafts": 1})

    def test_tiles_open_the_matching_publish_tab(self):
        self.account()
        tiles = {t["label"]: t["url"] for t in self.client.get(self.url).context["week"]}
        self.assertEqual(tiles["Drafts"], f"{self.publish_url}?mode=list&tab=drafts")
        self.assertEqual(tiles["In review"], f"{self.publish_url}?mode=list&tab=approvals")
