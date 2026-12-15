"""Multi-part Threads posts: in order, and a failed part retries alone."""

from unittest.mock import patch

import httpx
import pytest
from django.urls import reverse
from django.utils import timezone

from apps.composer.models import PlatformPost, Post
from apps.members.models import OrgMembership, WorkspaceMembership
from apps.publisher.engine import PublishEngine
from apps.social_accounts.models import SocialAccount
from apps.workspaces.models import Workspace
from providers.exceptions import APIError
from providers.threads import ThreadsProvider


class FakeThreads:
    """Enough of the Threads API to publish containers and list replies."""

    def __init__(self):
        self.published = []  # (id, text, reply_to)
        self.containers = {}
        self.fail_on = None
        self.lose_reply_on = None

    def request(self, method, url, *, data=None, params=None, **kwargs):
        if url.endswith("/me"):
            return httpx.Response(200, json={"id": "me-1"})
        if url.endswith("/threads") and method == "POST":
            container = f"c{len(self.containers) + 1}"
            self.containers[container] = data
            return httpx.Response(200, json={"id": container})
        if url.endswith("/threads_publish"):
            payload = self.containers[data["creation_id"]]
            text = payload["text"]
            if text == self.fail_on:
                raise APIError("Threads API error 500", status_code=500)
            post_id = f"t{len(self.published) + 1}"
            self.published.append((post_id, text, payload.get("reply_to_id")))
            if text == self.lose_reply_on:
                self.lose_reply_on = None
                raise APIError("Threads API error 500", status_code=500)
            return httpx.Response(200, json={"id": post_id})
        if url.endswith("/replies"):
            parent = url.split("/")[-2]
            replies = [
                {"id": i, "text": t, "is_reply_owned_by_me": True}
                for i, t, reply_to in self.published
                if reply_to == parent
            ]
            return httpx.Response(200, json={"data": replies})
        if url.endswith("/me/threads"):
            return httpx.Response(200, json={"data": []})
        raise AssertionError(f"unexpected call {method} {url}")


PARTS = ["Part two https://example.com/a", "Part three", "Part four"]


@pytest.fixture
def row(db, organization):
    workspace = Workspace.objects.create(organization=organization, name="ws")
    account = SocialAccount.objects.create(
        workspace=workspace,
        platform="threads",
        account_platform_id="me-1",
        account_name="Brand",
        oauth_access_token="t",
        token_expires_at=timezone.now() + timezone.timedelta(days=30),
    )
    post = Post.objects.create(workspace=workspace, caption="Part one")
    return PlatformPost.objects.create(post=post, social_account=account, status="publishing", thread_parts=PARTS)


def _attempt(row, fake):
    with patch.object(ThreadsProvider, "_request", lambda self, *a, **k: fake.request(*a, **k)):
        PublishEngine()._publish_platform_post(row)
    row.refresh_from_db()


def _retry(row, fake):
    row.status = "publishing"
    row.save(update_fields=["status"])
    _attempt(row, fake)


@pytest.mark.django_db
def test_four_parts_publish_as_one_chain_in_order(row):
    fake = FakeThreads()

    _attempt(row, fake)

    assert [text for _id, text, _parent in fake.published] == ["Part one", *PARTS]
    assert [parent for _id, _text, parent in fake.published] == [None, "t1", "t2", "t3"]
    assert (row.status, row.platform_post_id, row.thread_progress) == ("published", "t1", ["t1", "t2", "t3", "t4"])


@pytest.mark.django_db
def test_a_failed_part_retries_without_posting_the_others_again(row):
    fake = FakeThreads()
    fake.fail_on = "Part three"

    _attempt(row, fake)

    assert (row.status, row.thread_progress) == ("scheduled", ["t1", "t2"])
    assert row.publish_error.startswith("Part 3 of 4 didn't post. Parts 1–2 are live")

    fake.fail_on = None
    _retry(row, fake)

    assert [text for _id, text, _parent in fake.published] == ["Part one", *PARTS]
    assert (row.status, row.thread_progress) == ("published", ["t1", "t2", "t3", "t4"])


@pytest.mark.django_db
def test_a_part_that_went_out_despite_the_error_is_not_repeated(row):
    fake = FakeThreads()
    fake.lose_reply_on = "Part three"

    _attempt(row, fake)
    _retry(row, fake)

    assert [text for _id, text, _parent in fake.published] == ["Part one", *PARTS]
    assert row.status == "published"


@pytest.mark.django_db
def test_the_composer_saves_parts_and_refuses_a_long_one(client, user, organization, row):
    workspace = row.post.workspace
    OrgMembership.objects.filter(user=user).delete()
    OrgMembership.objects.create(user=user, organization=organization, org_role="owner")
    WorkspaceMembership.objects.filter(user=user).delete()
    WorkspaceMembership.objects.create(user=user, workspace=workspace, workspace_role="owner")
    client.force_login(user)
    url = reverse("composer:save_post", args=[workspace.id])
    form = {
        "action": "save_draft",
        "caption": "Root",
        "selected_accounts": str(row.social_account_id),
        "thread_panel": "1",
    }

    too_long = client.post(url, form | {"thread_part": ["ok", "x" * 501]})
    assert too_long.status_code == 400
    assert "Part 3 is 501 characters" in too_long.json()["errors"]["thread"]

    client.post(url, form | {"thread_part": ["second", "", "third"]})
    saved = PlatformPost.objects.get(post__caption="Root")
    assert saved.thread_parts == ["second", "third"]

    page = client.get(reverse("composer:compose_edit", args=[workspace.id, saved.post_id])).content.decode()
    assert 'id="composer-thread-parts"' in page and '["second", "third"]' in page
