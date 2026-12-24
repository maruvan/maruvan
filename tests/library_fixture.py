"""A storage with several projects of other kinds, for the search in all captures (FR-SRCH-02):
a channel, a blog, a folder of files in another collection, and a site as its pages."""

from __future__ import annotations

from pathlib import Path

from channel_fixture import CAPTURE, Channel, write_capture
from folder_fixture import Folder
from search_fixture import entity
from site_fixture import Site

CHANNEL, BLOG, FOLDER, PAGES = (f"{CAPTURE[:-2]}{number:02}" for number in (11, 12, 13, 14))
"""The captures of the projects ``channel``, ``blog``, ``folder`` and ``pages``."""
PAGE = "ent_page_1"


def write_library(storage: Path, *, pages: int = 3) -> None:
    channel, site, folder = Channel(40), Site(3), Folder(3)
    write_capture(
        storage,
        channel.files,
        channel.entities,
        url="https://t.me/lighthouse",
        resource_type="telegram.channel",
        strategy="telegram.channel.mtproto",
        name="channel",
        number=11,
    )
    write_capture(
        storage,
        site.files,
        site.entities(),
        url="https://blog.example.org",
        resource_type="website.wordpress",
        strategy="cms.wordpress.api",
        name="blog",
        number=12,
    )
    write_capture(
        storage,
        folder.files,
        folder.entities,
        url="https://cloud.example.org/s/lighthouse",
        resource_type="cloud.nextcloud",
        strategy="cloud.nextcloud.public",
        name="folder",
        collection="work",
        number=13,
    )
    write_capture(
        storage,
        {},
        [
            entity(
                f"https://pages.example.com/{n}",
                f"The schooner of page {n} came in with the storm, and the harbour was full.",
                title=f"Harbour {n}",
                kind="page",
                platform=None,
                id=f"ent_page_{n}",
                url=f"https://pages.example.com/{n}",
                created_at=f"202{n % 5}-03-01T12:00:00Z",
            )
            for n in range(1, pages + 1)
        ],
        url="https://pages.example.com/",
        resource_type="website.generic",
        strategy="web.site.http",
        name="pages",
        collection="work",
        number=14,
    )
