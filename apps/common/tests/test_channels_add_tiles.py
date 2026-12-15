"""Channels page "Add a channel" tiles.

YouTube's tile holds the connect page's generic video glyph rather than the logo
(policy III.F.2.a), and every tile carries an icon so the labels line up.
"""

from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from apps.accounts.models import User
from apps.members.models import OrgMembership, WorkspaceMembership
from apps.organizations.models import Organization
from apps.workspaces.models import Workspace

VIDEO_GLYPH = 'd="M15.75 10.5l4.72-4.72'


class ChannelsAddTilesTests(TestCase):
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

    def _tiles(self):
        resp = self.client.get(reverse("social_accounts:list", kwargs={"workspace_id": self.ws.id}))
        self.assertEqual(resp.status_code, 200)
        html = resp.content.decode()
        return html[html.index('id="add-channel-heading"') :]

    def test_youtube_tile_uses_the_generic_video_glyph(self):
        tiles = self._tiles()
        self.assertIn("YouTube", tiles)
        self.assertIn(VIDEO_GLYPH, tiles)
        self.assertNotIn("youtube-label", tiles)
        self.assertNotIn("icon-red.png", tiles)

    def test_at_most_four_tiles_with_a_link_to_the_full_list(self):
        tiles = self._tiles()
        self.assertLessEqual(tiles.count('class="bg-white rounded-xl border border-stone-200 p-3.5'), 4)
        self.assertIn(reverse("social_accounts:connect", kwargs={"workspace_id": self.ws.id}), tiles)
