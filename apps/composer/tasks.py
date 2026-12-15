"""Background tasks for the composer."""

import logging

from background_task import background
from django.core.exceptions import ValidationError

logger = logging.getLogger(__name__)


@background(schedule=0)
def attach_imported_media(post_id: str, urls: list, schedule_ids: list, user_id: str):
    """Fetch a CSV row's media, then schedule the rows that were waiting for it.

    The rows are drafts until their media is attached, so nothing can publish
    without the file the CSV asked for. If any file fails they stay drafts and
    the person who imported them is told why.
    """
    from apps.accounts.models import User
    from apps.media_library.quotas import StorageQuotaExceededError
    from apps.media_library.remote import RemoteMediaError, download_media
    from apps.media_library.services import create_asset
    from apps.media_library.tasks import process_media_asset

    from .models import PlatformPost, Post, PostMedia
    from .services import require_publishable, sync_post_scheduled_at

    post = Post.objects.select_related("workspace__organization").filter(id=post_id).first()
    if post is None:
        return
    user = User.objects.filter(id=user_id).first()

    problems = []
    # A task re-run after a crash must not attach the same files twice.
    if not post.media_attachments.exists():
        for position, url in enumerate(urls):
            try:
                with download_media(url) as upload:
                    asset = create_asset(
                        organization=post.workspace.organization,
                        workspace=post.workspace,
                        uploaded_file=upload,
                        uploaded_by=user,
                        source="csv_import",
                    )
                process_media_asset(str(asset.id))
                PostMedia.objects.create(post=post, media_asset=asset, position=position)
            except ValidationError as exc:
                problems.append(f"{url}: {' '.join(exc.messages)}")
            except StorageQuotaExceededError:
                problems.append(f"{url}: storage quota exceeded.")
            except RemoteMediaError as exc:
                problems.append(f"{url}: {exc}")

    if not problems:
        for platform_post in PlatformPost.objects.filter(id__in=schedule_ids, status="draft").select_related(
            "social_account", "post"
        ):
            try:
                require_publishable(platform_post)
            except ValueError as exc:
                problems.append(f"{platform_post.social_account}: {exc}")
                continue
            platform_post.transition_to("scheduled")
            platform_post.save(update_fields=[*PlatformPost.TRANSITION_FIELDS, "updated_at"])
        sync_post_scheduled_at(post)

    if problems and user is not None:
        _tell_importer(user, post, problems)


@background(schedule=0)
def purge_trash():
    """Delete trashed posts whose retention has passed. Runs daily."""
    from .trash import purge_expired

    count = purge_expired()
    if count:
        logger.info("Purged %d expired trashed posts", count)


def _tell_importer(user, post, problems: list[str]) -> None:
    from apps.notifications.engine import notify
    from apps.notifications.models import EventType

    try:
        notify(
            user,
            EventType.POST_FAILED,
            title="Imported post kept as a draft",
            body=f"“{post.caption_snippet}” was not scheduled. " + " ".join(problems),
            data={"post_id": str(post.id)},
        )
    except Exception:
        logger.exception("Could not tell %s that imported post %s stayed a draft", user.pk, post.pk)
