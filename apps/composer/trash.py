"""Deleted posts, kept for a while so they can be put back.

A deleted post is really deleted, so no query anywhere (the publisher's
included) has to know about trash. What Django would have cascaded away is
serialised first, and restoring writes it back.
"""

import json
import logging
from datetime import timedelta

from django.core import serializers
from django.db import models, router, transaction
from django.db.models.deletion import Collector
from django.utils import timezone

from .models import PlatformPost, Post, PostMedia, TrashedPost

logger = logging.getLogger(__name__)

RETENTION = timedelta(days=30)

# Not worth keeping: a queue slot is stale the moment it is freed.
_NOT_KEPT = {"calendar.queueentry"}
# YouTube API data may not outlive a deletion, so copies of it are not made.
_YOUTUBE_API_DATA = {"analytics.postinsightssnapshot", "publisher.publishlog"}


def _collect(objects):
    collector = Collector(using=router.db_for_write(Post))
    collector.collect(objects)
    instances = [obj for found in collector.data.values() for obj in found]
    for queryset in collector.fast_deletes:
        instances.extend(queryset)

    # Rows that survive but lose their pointer to what is deleted.
    links = []
    for (field, _value), groups in collector.field_updates.items():
        for group in groups:
            for obj in group:
                links.append(
                    [obj._meta.label_lower, str(obj.pk), field.attname, str(getattr(obj, field.attname))]
                )
    return instances, links


def _youtube_rows(post) -> set:
    return set(
        PlatformPost.objects.filter(post=post, social_account__platform="youtube").values_list("pk", flat=True)
    )


def _move_to_trash(post, objects, *, user, whole_post: bool):
    instances, links = _collect(objects)
    youtube = _youtube_rows(post)
    kept = [
        obj
        for obj in instances
        if obj._meta.label_lower not in _NOT_KEPT
        and not (obj._meta.label_lower in _YOUTUBE_API_DATA and obj.platform_post_id in youtube)
    ]
    rows = [obj for obj in kept if isinstance(obj, PlatformPost)]
    assets = {str(obj.media_asset_id) for obj in kept if isinstance(obj, PostMedia)}
    for row in rows:
        extra = row.platform_extra or {}
        assets.update(str(extra[key]) for key in ("thumbnail_asset_id", "cover_image_asset_id") if extra.get(key))

    return TrashedPost.objects.create(
        workspace_id=post.workspace_id,
        post_id=post.pk,
        author_id=post.author_id,
        deleted_by=user if user and user.is_authenticated else None,
        whole_post=whole_post,
        summary=(post.title or post.caption_snippet)[:200],
        account_ids=sorted({str(row.social_account_id) for row in rows}),
        asset_ids=sorted(assets),
        snapshot=serializers.serialize("json", kept),
        links=links,
    )


@transaction.atomic
def trash_post(post, *, user=None):
    """Delete ``post`` and everything under it, keeping a copy."""
    item = _move_to_trash(post, [post], user=user, whole_post=True)
    post.delete()
    return item


@transaction.atomic
def trash_platform_posts(post, rows, *, user=None):
    """Delete some of a post's channels; the whole post if none would be left."""
    rows = list(rows)
    if not rows:
        return None
    if not post.platform_posts.exclude(pk__in=[row.pk for row in rows]).exists():
        return trash_post(post, user=user)
    item = _move_to_trash(post, rows, user=user, whole_post=False)
    for row in rows:
        row.delete()
    return item


class RestoreError(ValueError):
    """Why nothing could be restored. The message is shown to the user."""


def _unique_sets(model):
    sets = [tuple(fields) for fields in model._meta.unique_together]
    sets += [tuple(c.fields) for c in model._meta.constraints if isinstance(c, models.UniqueConstraint) and c.fields]
    return sets


def _taken(obj) -> bool:
    """Whether something now holds this object's id or unique slot."""
    model = type(obj)
    if model._base_manager.filter(pk=obj.pk).exists():
        return True
    for fields in _unique_sets(model):
        values = {name: getattr(obj, model._meta.get_field(name).attname) for name in fields}
        if None not in values.values() and model._base_manager.filter(**values).exists():
            return True
    return False


def _restorable(entries):
    """Drop what can no longer be written back; blank optional dead pointers.

    An account, user or media file may be gone by now. Whatever required it goes
    too, and so does whatever required that.
    """
    kept = [entry for entry in entries if not _taken(entry.object)]
    present = {(type(e.object), str(e.object.pk)) for e in kept}
    changed = True
    while changed:
        changed = False
        for entry in list(kept):
            obj = entry.object
            for field in obj._meta.concrete_fields:
                if not (field.many_to_one or field.one_to_one):
                    continue
                value = getattr(obj, field.attname)
                target = field.related_model
                if value is None or (target, str(value)) in present:
                    continue
                if target._base_manager.filter(**{field.target_field.attname: value}).exists():
                    continue
                if field.null:
                    setattr(obj, field.attname, None)
                    continue
                kept.remove(entry)
                present.discard((type(obj), str(obj.pk)))
                changed = True
                break
    return kept


def _made_safe(obj) -> None:
    """A restored post never publishes by itself."""
    if isinstance(obj, PlatformPost) and obj.status in ("scheduled", "publishing"):
        obj.status = "draft"
        obj.retry_count = 0
        obj.next_retry_at = None
        obj.publish_error = ""
    elif obj._meta.label_lower == "calendar.recurrencerule":
        obj.is_active = False


@transaction.atomic
def restore(item: TrashedPost) -> Post:
    """Put a trashed item back and remove it from the trash."""
    from django.apps import apps

    from .services import sync_post_scheduled_at

    item = TrashedPost.objects.select_for_update().get(pk=item.pk)
    entries = list(serializers.deserialize("json", item.snapshot, ignorenonexistent=True))
    kept = _restorable(entries)
    if not any(isinstance(e.object, Post | PlatformPost) for e in kept):
        if not item.whole_post and not Post.objects.filter(pk=item.post_id).exists():
            raise RestoreError("The post these channels belonged to is deleted. Restore the post itself first.")
        raise RestoreError("Nothing can be restored: the post is already back, or its account is gone.")

    for entry in kept:
        _made_safe(entry.object)
        entry.save()
    for label, pk, attname, value in item.links:
        model = apps.get_model(label)
        model._base_manager.filter(pk=pk, **{f"{attname}__isnull": True}).update(**{attname: value})

    post = Post.objects.get(pk=item.post_id)
    sync_post_scheduled_at(post)
    item.delete()
    return post


def forget_account(account_id) -> None:
    """Remove an account's rows from the trash (used when its data must go now)."""
    account_id = str(account_id)
    for item in TrashedPost.objects.filter(account_ids__contains=[account_id]):
        records = json.loads(item.snapshot)
        gone = {
            r["pk"]
            for r in records
            if r["model"] == "composer.platformpost" and str(r["fields"].get("social_account")) == account_id
        }
        item.snapshot = json.dumps(
            [r for r in records if r["pk"] not in gone and r["fields"].get("platform_post") not in gone]
        )
        item.account_ids = [a for a in item.account_ids if a != account_id]
        item.save(update_fields=["snapshot", "account_ids"])


def purge_expired() -> int:
    deleted, _ = TrashedPost.objects.filter(deleted_at__lt=timezone.now() - RETENTION).delete()
    return deleted
