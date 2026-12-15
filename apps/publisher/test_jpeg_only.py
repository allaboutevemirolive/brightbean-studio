"""Instagram takes JPEG only, so other still images are converted on the way out."""

import io
from unittest.mock import MagicMock, patch

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from PIL import Image

from apps.composer.models import PlatformPost, Post, PostMedia
from apps.media_library.models import MediaAsset
from apps.media_library.services import delete_asset
from apps.publisher.engine import PublishEngine
from apps.social_accounts.models import SocialAccount
from apps.workspaces.models import Workspace
from config.urls import PUBLIC_MEDIA_PREFIXES
from providers.types import PostType, PublishResult


@pytest.fixture
def workspace(db, organization, settings, tmp_path):
    settings.MEDIA_ROOT = tmp_path
    return Workspace.objects.create(name="JPEG WS", organization=organization)


def _png_asset(workspace):
    data = io.BytesIO()
    Image.new("RGBA", (8, 8), (255, 0, 0, 0)).save(data, format="PNG")
    return MediaAsset.objects.create(
        organization=workspace.organization,
        workspace=workspace,
        filename="pic.png",
        file=SimpleUploadedFile("pic.png", data.getvalue()),
        media_type="image",
        mime_type="image/png",
        file_size=data.tell(),
    )


def _published_url(workspace, platform, asset):
    account = SocialAccount.objects.create(
        workspace=workspace, platform=platform, account_platform_id="1", account_name="a", oauth_access_token="t"
    )
    post = Post.objects.create(workspace=workspace, caption="hi")
    PostMedia.objects.create(post=post, media_asset=asset)
    row = PlatformPost.objects.create(post=post, social_account=account, status="publishing")
    provider = MagicMock(supported_post_types=[PostType.IMAGE], needs_local_media=False, publish_is_async=False)
    provider.publish_post.return_value = PublishResult(platform_post_id="p1")
    with patch("apps.publisher.engine._provider_and_access_token", return_value=(provider, "t")):
        PublishEngine()._dispatch_to_provider(row)
    return provider.publish_post.call_args.args[1].media_urls[0]


@pytest.mark.django_db
def test_instagram_is_sent_a_jpeg_copy(workspace, tmp_path):
    asset = _png_asset(workspace)

    url = _published_url(workspace, "instagram", asset)

    assert url.endswith(".jpg") and f"media_library/renditions/{asset.id}/" in url
    # Instagram fetches it: it has to sit where media is publicly served.
    path = url.split("/media/", 1)[1]
    assert path.startswith(PUBLIC_MEDIA_PREFIXES)
    (copy,) = (tmp_path / "media_library" / "renditions" / str(asset.id)).iterdir()
    with Image.open(copy) as image:
        # Transparent pixels become white rather than black.
        assert image.format == "JPEG" and image.getpixel((0, 0)) == (255, 255, 255)


@pytest.mark.django_db
def test_other_platforms_get_the_original(workspace):
    assert _published_url(workspace, "threads", _png_asset(workspace)).endswith(".png")


@pytest.mark.django_db
def test_deleting_the_asset_removes_the_copy(workspace, tmp_path):
    asset = _png_asset(workspace)
    _published_url(workspace, "instagram", asset)
    PostMedia.objects.all().delete()

    delete_asset(asset)

    assert not list((tmp_path / "media_library" / "renditions").rglob("*.jpg"))
