"""Post access and edits shared by the REST routes and the MCP tools.

Both surfaces must see the same posts and refuse the same changes.
"""

from django.db import transaction
from django.db.models import Exists, OuterRef
from django.utils import timezone

from apps.composer.models import PlatformPost, Post, PostMedia
from apps.composer.services import media_change_blocker, sync_post_scheduled_at, usable_media_types
from apps.composer.trash import trash_post
from apps.media_library.models import MediaAsset


class PostChangeError(ValueError):
    """A change that can't be made. ``status`` is the HTTP status it maps to."""

    def __init__(self, message: str, status: int = 422):
        self.status = status
        super().__init__(message)


def visible_posts(api_key):
    """Posts this key may see: in its workspace, with *every* target allowlisted."""
    allowed = [sa.id for sa in api_key.social_accounts.all()]
    # A key can lose its last account. Fail closed rather than relying on an
    # empty ``__in`` inside an ``exclude``.
    if not allowed:
        return Post.objects.none()
    children = PlatformPost.objects.filter(post_id=OuterRef("pk"))
    return (
        Post.objects.filter(workspace_id=api_key.workspace_id)
        .filter(Exists(children))
        .exclude(Exists(children.exclude(social_account_id__in=allowed)))
    )


def filtered_posts(api_key, *, status=None, scheduled_after=None, scheduled_before=None):
    """``visible_posts`` newest first, narrowed by channel status or scheduled time."""
    posts = visible_posts(api_key)
    if status:
        if status not in PlatformPost.Status.values:
            raise PostChangeError(f"status must be one of {', '.join(PlatformPost.Status.values)}")
        posts = posts.filter(Exists(PlatformPost.objects.filter(post_id=OuterRef("pk"), status=status)))
    if scheduled_after:
        posts = posts.filter(scheduled_at__gte=scheduled_after)
    if scheduled_before:
        posts = posts.filter(scheduled_at__lt=scheduled_before)
    # ``id`` breaks ties so offset pagination is stable.
    return posts.order_by("-created_at", "id").prefetch_related("platform_posts__social_account")


@transaction.atomic
def update_post(
    post,
    *,
    caption=None,
    title=None,
    first_comment=None,
    internal_notes=None,
    media_asset_ids=None,
    scheduled_at=None,
    proposed_publish_at=None,
):
    """Change the given fields; None leaves one as it is.

    Everything is checked before anything is written, so a refused change
    leaves the post exactly as it was.
    """
    if not post.is_editable:
        raise PostChangeError(f"Post is not editable in status {post.status}.", status=409)

    wanted, assets = [], {}
    if media_asset_ids is not None:
        wanted = list(media_asset_ids)
        assets = {a.id: a for a in MediaAsset.objects.filter(id__in=wanted, workspace=post.workspace)}
        missing = [i for i in wanted if i not in assets]
        if missing:
            raise PostChangeError(f"Media asset(s) not in workspace: {missing}")
        # A scheduled post may be edited, but not into one it can't publish.
        reason = media_change_blocker(post, media_types_after=usable_media_types(assets[i] for i in wanted))
        if reason:
            raise PostChangeError(reason)

    changed = []
    for name, value in (
        ("caption", caption),
        ("title", title),
        ("first_comment", first_comment),
        ("internal_notes", internal_notes),
        # A draft-stage suggestion; it never reaches the publisher.
        ("proposed_publish_at", proposed_publish_at),
    ):
        if value is not None:
            setattr(post, name, value)
            changed.append(name)
    if scheduled_at is not None:
        # Re-times the channels already scheduled; drafts are unaffected.
        # ``update()`` skips ``auto_now``, hence the explicit ``updated_at``.
        post.platform_posts.filter(status="scheduled").update(scheduled_at=scheduled_at, updated_at=timezone.now())
        post.scheduled_at = scheduled_at
        changed.append("scheduled_at")
    if media_asset_ids is not None:
        post.media_attachments.all().delete()
        for position, asset_id in enumerate(wanted):
            PostMedia.objects.create(post=post, media_asset=assets[asset_id], position=position)

    if changed:
        post.save(update_fields=[*changed, "updated_at"])
    sync_post_scheduled_at(post)
    return post


def delete_post(post, *, user=None) -> None:
    """Move a post that hasn't gone out to the trash."""
    if any(pp.status in PlatformPost.PROTECTED_STATUSES for pp in post.platform_posts.all()):
        raise PostChangeError(
            "This post is published or publishing on at least one channel. Delete it in the app if you must.",
            status=409,
        )
    trash_post(post, user=user)
