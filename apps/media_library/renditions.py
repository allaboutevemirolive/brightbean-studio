"""Copies of a media asset in the format a platform insists on.

Platforms that fetch media from a URL need the copy hosted beside the original,
so it is written to the same storage, once, and removed with the asset.
"""

import hashlib
import io
import logging

from django.core.files.base import ContentFile

from .services import open_image

logger = logging.getLogger(__name__)

# Under media_library/ because only the folders in ``config.urls``'s
# PUBLIC_MEDIA_PREFIXES (and the Caddyfile) are served, and the platform has to
# be able to fetch this.
_PREFIX = "media_library/renditions"
# Instagram's ceiling for a photo.
_MAX_JPEG_BYTES = 8 * 1024 * 1024
_QUALITIES = (92, 85, 75)


def needs_jpeg(asset) -> bool:
    """Whether a still image is stored in a format a JPEG-only platform refuses."""
    if asset.media_type != "image":
        return False
    if asset.mime_type:
        return asset.mime_type in ("image/png", "image/webp")
    return str(asset.file.name).lower().endswith((".png", ".webp"))


def _directory(asset) -> str:
    return f"{_PREFIX}/{asset.id}"


def _to_jpeg(source) -> bytes:
    from PIL import Image, ImageOps

    with open_image(source) as image:
        upright = ImageOps.exif_transpose(image) or image
        if upright.mode in ("RGBA", "LA") or (upright.mode == "P" and "transparency" in upright.info):
            # JPEG has no transparency; white is what a feed shows behind it.
            layered = upright.convert("RGBA")
            flat = Image.new("RGB", layered.size, "white")
            flat.paste(layered, mask=layered.getchannel("A"))
        else:
            flat = upright.convert("RGB")
        for quality in _QUALITIES:
            out = io.BytesIO()
            flat.save(out, format="JPEG", quality=quality, optimize=True)
            if out.tell() <= _MAX_JPEG_BYTES:
                break
        return out.getvalue()


def jpeg_url(asset) -> str:
    """URL of a JPEG copy of ``asset``, making it on first use."""
    storage = asset.file.storage
    # Named after the source file, so an edited asset gets a new copy.
    digest = hashlib.sha256(asset.file.name.encode()).hexdigest()[:16]
    name = f"{_directory(asset)}/{digest}.jpg"
    if not storage.exists(name):
        with asset.file.open("rb") as source:
            data = _to_jpeg(source)
        name = storage.save(name, ContentFile(data))
    return storage.url(name)


def delete_renditions(asset) -> None:
    """Best effort: a leftover copy must not stop the asset being deleted."""
    if not asset.file:
        return
    storage = asset.file.storage
    try:
        _folders, files = storage.listdir(_directory(asset))
        for filename in files:
            storage.delete(f"{_directory(asset)}/{filename}")
    except FileNotFoundError:
        return
    except Exception:
        logger.warning("Could not remove renditions of asset %s", asset.id, exc_info=True)
