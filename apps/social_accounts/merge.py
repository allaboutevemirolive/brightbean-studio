"""Fold a re-connected account back into the one that holds its history.

Accounts are matched on the platform's user id, and Threads (among others) gives
the same person a different id under each app. Moving to a new app therefore adds
a second account beside the old one, which keeps every post and the dead login.
"""

from typing import cast

from django.db import models, transaction

from .models import SocialAccount

# What describes the live connection. Everything else on the older row — its id,
# connected_at, limits and history — is what makes it worth keeping.
_CONNECTION_FIELDS = (
    "account_platform_id",
    "account_name",
    "account_handle",
    "avatar_url",
    "follower_count",
    "oauth_access_token",
    "oauth_refresh_token",
    "token_expires_at",
    "oauth_facebook_user_access_token",
    "facebook_user_token_expires_at",
    "instance_url",
    "webhook_target_id",
    "messaging_access",
    "missing_scopes",
    "connection_status",
    "archived_at",
    "last_error",
    "last_error_reason",
    "last_error_advice",
    "last_health_check_at",
    "analytics_needs_reconnect",
    "webhooks_active",
    "webhook_error",
    "webhook_error_detail",
    "webhook_needs_reconnect",
    "webhook_retry_count",
)


class MergeError(ValueError):
    """The two accounts can't be merged. The message is shown to the user."""


def _handle(account) -> str:
    return account.account_handle.strip().lstrip("@").lower()


def looks_like_same_account(older, newer) -> bool:
    """Same platform and handle under a different platform id.

    YouTube ids don't change with the app, and its data has deletion rules of its
    own. A Mastodon handle is only unique within its server.
    """
    return (
        older.pk != newer.pk
        and older.workspace_id == newer.workspace_id
        and older.platform == newer.platform
        and older.platform != "youtube"
        and bool(_handle(older))
        and _handle(older) == _handle(newer)
        and older.account_platform_id != newer.account_platform_id
        and (older.platform != "mastodon" or older.instance_url == newer.instance_url)
    )


def mark_duplicates(accounts) -> list:
    """Set ``account.duplicate_of`` on each account that repeats an older one."""
    rows = sorted(accounts, key=lambda a: a.connected_at)
    for index, account in enumerate(rows):
        account.duplicate_of = next((old for old in rows[:index] if looks_like_same_account(old, account)), None)
    return accounts


def _unique_sets(model, field_name: str) -> list[tuple]:
    sets = [tuple(fields) for fields in model._meta.unique_together if field_name in fields]
    sets += [
        tuple(constraint.fields)
        for constraint in model._meta.constraints
        if isinstance(constraint, models.UniqueConstraint) and field_name in constraint.fields
    ]
    if model._meta.get_field(field_name).unique:
        sets.append((field_name,))
    return sets


def _resolve_shared_posts(keep, fresh) -> None:
    """A post targeting both accounts can keep only one of the two rows."""
    from apps.composer.models import PlatformPost

    published = PlatformPost.PROTECTED_STATUSES
    for row in PlatformPost.objects.filter(social_account=fresh, post__platform_posts__social_account=keep):
        other = PlatformPost.objects.get(post_id=row.post_id, social_account=keep)
        if row.status in published and other.status in published:
            raise MergeError(
                "A post was published to both accounts, so they look like two different accounts. Nothing was changed."
            )
        (other if row.status in published else row).delete()


def _move_relations(keep, fresh) -> None:
    """Point everything that belongs to ``fresh`` at ``keep``.

    Walks the model's relations rather than naming them, so a table added later
    is moved too instead of being cascade-deleted with ``fresh``. A row that
    would collide with one ``keep`` already has stays behind and goes with it.
    """
    for relation in SocialAccount._meta.related_objects:
        field = relation.field.name
        if relation.many_to_many:
            for owner in cast(type[models.Model], relation.related_model)._base_manager.filter(**{field: fresh}):
                getattr(owner, field).add(keep)
            continue
        model = cast(type[models.Model], relation.related_model)
        uniques = _unique_sets(model, field)
        for row in model._base_manager.filter(**{field: fresh}):
            collides = any(
                model._base_manager.filter(
                    # For a foreign key this is the id, without loading the row.
                    **{name: row.serializable_value(name) for name in fields if name != field},
                    **{field: keep},
                ).exists()
                for fields in uniques
            )
            if not collides:
                model._base_manager.filter(pk=row.pk).update(**{field: keep})


@transaction.atomic
def merge_accounts(keep: SocialAccount, fresh: SocialAccount) -> SocialAccount:
    """Give ``keep`` the connection held by ``fresh``, then delete ``fresh``."""
    locked = {
        account.pk: account for account in SocialAccount.objects.select_for_update().filter(pk__in=[keep.pk, fresh.pk])
    }
    older, newer = locked.get(keep.pk), locked.get(fresh.pk)
    if older is None or newer is None or not looks_like_same_account(older, newer):
        raise MergeError("These accounts can no longer be merged.")
    keep, fresh = older, newer

    _resolve_shared_posts(keep, fresh)
    _move_relations(keep, fresh)

    connection = {name: getattr(fresh, name) for name in _CONNECTION_FIELDS}
    # Freed first: (workspace, platform, account_platform_id) is unique.
    fresh.delete()
    for name, value in connection.items():
        setattr(keep, name, value)
    keep.save()
    return keep
