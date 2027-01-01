"""Detector of public shares of Nextcloud and ownCloud (``…/s/<token>`` links)."""

from __future__ import annotations

import base64
import json
import re
from typing import ClassVar
from urllib.parse import urlsplit

from maruvan_core.detect import ProbeContext, make_candidate
from maruvan_core.plugin_api import ResourceCandidate

from .share import Share

NOT_NEXTCLOUD_HOSTS = frozenset({"t.me", "telegram.me", "telegram.dog"})
"""Hosts whose ``/s/<name>`` links are something else: the Telegram web preview."""

_MARKERS = re.compile(rb"sharingToken|nextcloud|owncloud|oc-dialog|files_sharing", re.IGNORECASE)
_PASSWORD_FORM = re.compile(rb"/s/[A-Za-z0-9]+/authenticate", re.IGNORECASE)
"""The password page of a protected share posts to ``/s/<token>/authenticate``."""
_MIMETYPE = re.compile(rb'name="mimetype"[^>]*value="([^"]+)"|id="mimetype"[^>]*value="([^"]+)"')
"""The share page of older versions names the type of the shared item."""
_STATE = re.compile(rb'initial-state-files_sharing-(view|filename)"\s+value="([A-Za-z0-9+/=]+)"')
"""The share page of newer versions: what it shows and the name, each as JSON in base64."""


class NextcloudDetector:
    id: ClassVar[str] = "nextcloud"
    priority: ClassVar[int] = 85
    generic: ClassVar[bool] = False

    def match_url(self, url: str) -> float:
        # the /s/<token> shape is common: the probe confirms the server before the
        # candidate counts, so a confirmed share hides generic page candidates
        if (urlsplit(url).hostname or "").lower() in NOT_NEXTCLOUD_HOSTS:
            return 0.0
        return 1.0 if Share.from_url(url) is not None else 0.0

    async def probe(self, url: str, ctx: ProbeContext) -> list[ResourceCandidate]:
        share = Share.from_url(url)
        if share is None:
            return []
        page = await ctx.try_get(url)
        if page is None or page.status >= 400:
            return []
        status = await ctx.try_get(share.status_url)
        product = _product(status.body if status is not None and status.status == 200 else b"")
        if product is None and not _MARKERS.search(page.body):
            return []
        product = product or "Nextcloud"
        evidence = [f"{product} share link", f"status.php: {'yes' if status else 'no answer'}"]
        protected = bool(_PASSWORD_FORM.search(page.body))
        state = _state(page.body)
        scope = _scope(page.body, state)
        return [
            make_candidate(
                "cloud.nextcloud",
                scope,
                url,
                confidence=0.95,
                title=state.get("filename") or share.token,
                platform="owncloud" if product.lower() == "owncloud" else "nextcloud",
                evidence=evidence,
                access={"level": "needs_auth" if protected else "public"},
                attributes={"token": share.token, "path": share.path, "product": product},
            )
        ]


def _state(body: bytes) -> dict[str, str]:
    """What the page of a share says for its own scripts."""
    found = {}
    for key, value in _STATE.findall(body):
        try:
            text = json.loads(base64.b64decode(value))
        except ValueError:
            continue
        if isinstance(text, str):
            found[key.decode()] = text
    return found


def _scope(body: bytes, state: dict[str, str]) -> str:
    """``file`` when the page says the share is one file, else ``folder``."""
    if "view" in state:
        return "file" if state["view"] == "public-file-share" else "folder"
    match = _MIMETYPE.search(body)
    mimetype = (match.group(1) or match.group(2)) if match else None
    return "file" if mimetype and mimetype != b"httpd/unix-directory" else "folder"


def _product(body: bytes) -> str | None:
    """``productname`` of ``status.php``, the JSON every Nextcloud and ownCloud serves."""
    try:
        data = json.loads(body.decode("utf-8", errors="replace")) if body else None
    except ValueError:
        return None
    if not isinstance(data, dict) or "installed" not in data:
        return None
    name = data.get("productname")
    return str(name) if name else "Nextcloud"


__all__ = ["NextcloudDetector"]
