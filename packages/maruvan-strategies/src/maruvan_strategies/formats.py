"""Schemas of what the built-in strategies write (FR-ENT-08, FR-ENT-09).

Each strategy declares ``produces``: the kinds and platform of its entities, the JSON Schema
of their ``extra`` (``maruvan-schemas``, ``extra/<strategy id>``) and the formats of its raw
files. The runner writes the identifiers into the manifest, so a viewer knows how to read a
capture without guessing from paths. Formats are described in
``docs/concepts/capture-package.md``; a change of their structure gets a new version.
"""

from __future__ import annotations

from maruvan_core.plugin_api import ArtifactFormat


def format_id(name: str, version: str = "1.0") -> str:
    """Identifier of a format of raw files described in the documentation."""
    return f"urn:maruvan:format:{name}:{version}"


def extra_schema(strategy_id: str) -> str:
    """``$id`` of the schema of ``extra`` of the entities of a built-in strategy."""
    return f"urn:maruvan:schema:extra:{strategy_id}:1.0"


WIKI_FORMATS = (
    ArtifactFormat(
        "wiki/site.json", format_id("wiki-site"), "The wiki: name, version, language, limits."
    ),
    ArtifactFormat(
        "wiki/pages.jsonl",
        format_id("wiki-pages"),
        "One line per page: its fields of the wiki and status.",
    ),
    ArtifactFormat(
        "wiki/revisions.jsonl.gz",
        format_id("wiki-revisions"),
        "One line per saved revision with its source.",
    ),
    ArtifactFormat(
        "wiki/files.jsonl",
        format_id("wiki-files"),
        "One line per file or attachment: listing, status, saved path.",
    ),
)
MEDIAWIKI_FORMATS = (
    *WIKI_FORMATS,
    ArtifactFormat(
        "wiki/logs.jsonl.gz",
        format_id("mediawiki-logs"),
        "Log events of the wiki as the API gives them.",
    ),
    ArtifactFormat(
        "wiki/dump.xml.gz",
        format_id("mediawiki-export-xml"),
        "Pages in the XML of Special:Export; the root element names its version.",
    ),
)

TELEGRAM_PREVIEW_FORMATS = (
    ArtifactFormat(
        "raw/telegram_preview/channel.json",
        format_id("telegram-preview-channel"),
        "The channel as its preview page shows it.",
    ),
    ArtifactFormat(
        "raw/telegram_preview/messages.jsonl",
        format_id("telegram-preview-messages"),
        "One line per message parsed from the preview pages.",
    ),
)

TELEGRAM_MTPROTO_FORMATS = (
    ArtifactFormat(
        "raw/telegram/channel.json",
        format_id("telegram-mtproto-channel"),
        "The chat as Telegram gives it: title, about, counters, saved photo.",
    ),
    ArtifactFormat(
        "raw/telegram/messages.jsonl",
        format_id("telegram-mtproto-messages"),
        "One line per message with its media and saved files.",
    ),
    ArtifactFormat(
        "raw/telegram/comments.jsonl",
        format_id("telegram-mtproto-comments"),
        "One line per comment: post_id and the fields of a message.",
    ),
    ArtifactFormat(
        "raw/telegram/accounts.jsonl",
        format_id("telegram-mtproto-accounts"),
        "One line per user, bot or chat that wrote messages.",
    ),
)

GDRIVE_FORMATS = (
    ArtifactFormat(
        "raw/gdrive/inventory.jsonl",
        format_id("gdrive-inventory"),
        "One line per listed item with the result of its download and checksum check.",
    ),
)

YANDEX_DISK_FORMATS = (
    ArtifactFormat(
        "raw/yadisk/inventory.jsonl",
        format_id("yandex-disk-inventory"),
        "One line per listed item with the result of its download and checksum check.",
    ),
    ArtifactFormat(
        "raw/ydiskarc/_metadata.json",
        format_id("ydiskarc-metadata"),
        "_metadata.json of ydiskarc: the API answer for the shared folder.",
    ),
    ArtifactFormat(
        "raw/ydiskarc/*/_metadata.json",
        format_id("ydiskarc-metadata"),
        "_metadata.json of ydiskarc: the API answer for a folder inside it.",
    ),
)

BROWSER_FORMATS = (
    ArtifactFormat(
        "raw/browser/pages.jsonl",
        format_id("browser-pages"),
        "One line per page: what the browser showed, title and text included.",
    ),
)

BROWSERTRIX_FORMATS = (
    ArtifactFormat(
        "raw/browsertrix-crawler/*ages.jsonl",
        format_id("browsertrix-pages"),
        "One line per page as Browsertrix Crawler lists it, or per address that it left out.",
    ),
)

FEED_FORMATS = (
    ArtifactFormat(
        "raw/feed/pages.jsonl",
        format_id("feed-pages"),
        "One line per page of the feed: its address, its file, what is wrong with it.",
    ),
    ArtifactFormat(
        "raw/feed/media.jsonl",
        format_id("feed-media"),
        "One line per file that the feed names: what it says of it and what became of it.",
    ),
)

VIDEO_FORMATS = (
    ArtifactFormat(
        "raw/yt-dlp/videos.jsonl",
        format_id("yt-dlp-videos"),
        "One line per video: its files, or why it is not there.",
    ),
    ArtifactFormat(
        "raw/yt-dlp/lists.jsonl",
        format_id("yt-dlp-lists"),
        "One line per channel or playlist: its videos in their order.",
    ),
    ArtifactFormat(
        "raw/yt-dlp/*.info.json",
        format_id("yt-dlp-info"),
        "What yt-dlp says of a video or a list, without cookies and short-lived addresses.",
    ),
)

WEB_ARCHIVE_FORMATS = (
    ArtifactFormat(
        "raw/warc/files.jsonl",
        format_id("warc-files"),
        "One line per WARC file: the file it came from, its checksum there and its records.",
    ),
)

MIRROR_FORMATS = (
    ArtifactFormat(
        "raw/mirror/files.jsonl",
        format_id("mirror-files"),
        "One line per file of the mirror: its path, its address and what the address comes from.",
    ),
    ArtifactFormat(
        "raw/mirror/mirror.json",
        format_id("mirror-import"),
        "The folder of the mirror, what made it, and what was left out.",
    ),
    ArtifactFormat(
        "raw/mirror/new.zip",
        format_id("httrack-cache"),
        "hts-cache/new.zip of HTTrack: the pages as the site sent them, with their headers.",
    ),
)

TELEGRAM_DESKTOP_FORMATS = (
    ArtifactFormat(
        "raw/telegram_desktop/result.json",
        format_id("telegram-desktop-chat"),
        "The chat as Telegram Desktop exported it, byte for byte.",
    ),
    ArtifactFormat(
        "raw/telegram_desktop/files.jsonl",
        format_id("telegram-desktop-files"),
        "One line per file that a message names: where it is, or why it is not there.",
    ),
    ArtifactFormat(
        "raw/telegram_desktop/import.json",
        format_id("telegram-desktop-import"),
        "The file of the export, its checksum, the chat and the time zone of its times.",
    ),
)

TAKEOUT_FORMATS = (
    ArtifactFormat(
        "raw/takeout/files.jsonl",
        format_id("takeout-files"),
        "One line per file: its archive, its path in the export and its copy in the package.",
    ),
)

MAIL_FORMATS = (
    ArtifactFormat(
        "raw/mail/folders.jsonl",
        format_id("mail-folders"),
        "One line per mail folder: its path in the mail and its folder in the package.",
    ),
    ArtifactFormat(
        "raw/mail/messages.jsonl",
        format_id("mail-messages"),
        "One line per message: where it was in the source and its EML file.",
    ),
)

WPARC_FORMATS = (
    ArtifactFormat(
        "raw/wparc/*",
        format_id("wparc-dump"),
        "Native output of wparc dump: JSONL per REST API route; its version is in software.",
    ),
)

__all__ = [
    "BROWSERTRIX_FORMATS",
    "BROWSER_FORMATS",
    "FEED_FORMATS",
    "GDRIVE_FORMATS",
    "MAIL_FORMATS",
    "MEDIAWIKI_FORMATS",
    "MIRROR_FORMATS",
    "TAKEOUT_FORMATS",
    "TELEGRAM_MTPROTO_FORMATS",
    "TELEGRAM_PREVIEW_FORMATS",
    "VIDEO_FORMATS",
    "WEB_ARCHIVE_FORMATS",
    "WIKI_FORMATS",
    "WPARC_FORMATS",
    "YANDEX_DISK_FORMATS",
    "extra_schema",
    "format_id",
]
