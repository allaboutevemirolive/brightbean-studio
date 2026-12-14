"""Download a media file from a URL a user typed, without becoming their proxy.

The address comes from user input and the result lands in their media library, so
every hop is resolved, checked to be public, and then connected to *at that
address* — a second DNS lookup cannot send the request somewhere else.
"""

import os
import tempfile
from urllib.parse import unquote, urljoin, urlparse, urlunparse

import httpx
from django.conf import settings
from django.core.files.uploadedfile import UploadedFile

from apps.common.validators import resolve_public_ip

_MAX_REDIRECTS = 5
_REDIRECTS = (301, 302, 303, 307, 308)
_TIMEOUT = 30.0
DEFAULT_MAX_BYTES = 200 * 1024 * 1024


class RemoteMediaError(ValueError):
    """The URL could not be turned into a file. The message is shown to the user."""


def max_remote_bytes() -> int:
    return int(getattr(settings, "MEDIA_REMOTE_MAX_BYTES", DEFAULT_MAX_BYTES))


def _pinned_request(url: str) -> tuple[str, dict, dict]:
    """``url`` rewritten to its checked IP, with the headers that keep it working."""
    ip = resolve_public_ip(url)
    if not ip:
        raise RemoteMediaError("The address must be a public http or https URL.")
    parsed = urlparse(url)
    netloc = f"[{ip}]" if ":" in ip else ip
    host = parsed.hostname or ""
    if parsed.port:
        netloc = f"{netloc}:{parsed.port}"
        host = f"{host}:{parsed.port}"
    return urlunparse(parsed._replace(netloc=netloc)), {"Host": host}, {"sni_hostname": parsed.hostname}


def _filename_from(url: str) -> str:
    return os.path.basename(unquote(urlparse(url).path)) or "upload"


def download_media(url: str) -> UploadedFile:
    """Fetch ``url`` into a temporary file ready for ``create_asset``.

    The caller closes the returned file, which deletes it.
    """
    limit = max_remote_bytes()
    current = url.strip()
    try:
        with httpx.Client(timeout=_TIMEOUT, follow_redirects=False) as client:
            for _ in range(_MAX_REDIRECTS + 1):
                target, headers, extensions = _pinned_request(current)
                with client.stream("GET", target, headers=headers, extensions=extensions) as response:
                    if response.status_code in _REDIRECTS and response.headers.get("Location"):
                        current = urljoin(current, response.headers["Location"])
                        continue
                    if response.status_code != 200:
                        raise RemoteMediaError(f"The server answered HTTP {response.status_code}.")
                    handle = tempfile.NamedTemporaryFile()  # noqa: SIM115 - the caller owns it
                    size = 0
                    for chunk in response.iter_bytes():
                        size += len(chunk)
                        if size > limit:
                            handle.close()
                            raise RemoteMediaError(f"The file is larger than {limit // (1024 * 1024)} MB.")
                        handle.write(chunk)
                    handle.flush()
                    handle.seek(0)
                    return UploadedFile(file=handle, name=_filename_from(current), size=size)
    except httpx.HTTPError as exc:
        raise RemoteMediaError("The file could not be downloaded.") from exc
    raise RemoteMediaError("The address redirects too many times.")
