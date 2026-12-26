"""Reading the web preview of a Telegram channel: ``t.me/<name>`` and ``t.me/s/<name>``.

The markup is Telegram's and changes without notice; the class names used here were
checked against live pages in December 2026. Canary tests on real channels catch changes
(NFR-MAINT-04).
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import parse_qsl, urljoin, urlsplit

from ..htmltree import Node, parse, sanitize

TELEGRAM_HOSTS = frozenset({"t.me", "www.t.me", "telegram.me", "www.telegram.me", "telegram.dog"})
PUBLIC_ORIGIN = "https://t.me"
_NAME = re.compile(r"^[A-Za-z][A-Za-z0-9_]{3,31}$")
_RESERVED = frozenset({"s", "c", "joinchat", "share", "addstickers", "proxy", "socks", "iv"})
_COUNT = re.compile(r"^([0-9]+(?:[.,][0-9]+)?)\s*([KMB]?)$", re.IGNORECASE)
_MULTIPLIER = {"": 1, "K": 1_000, "M": 1_000_000, "B": 1_000_000_000}
STICKERS = (
    "tgme_widget_message_sticker",
    "tgme_widget_message_tgsticker",
    "tgme_widget_message_videosticker",
)


@dataclass
class ChannelRef:
    name: str
    origin: str
    """``https://t.me`` for Telegram; the origin of the target for a test server or mirror."""

    @property
    def page_url(self) -> str:
        return f"{self.origin}/{self.name}"

    @property
    def feed_url(self) -> str:
        return f"{self.origin}/s/{self.name}"

    def post_url(self, message_id: int) -> str:
        """The widget of one message: a small page that also says that there is no such one."""
        return f"{self.origin}/{self.name}/{message_id}?embed=1"

    def before_url(self, before: int) -> str:
        return f"{self.feed_url}?before={before}"

    @property
    def public_url(self) -> str:
        return f"{PUBLIC_ORIGIN}/{self.name}"


def channel_ref(url: str) -> ChannelRef | None:
    """The public channel of ``t.me/<name>``, ``t.me/s/<name>`` or ``t.me/<name>/<id>``."""
    parts = urlsplit(url.strip())
    host = (parts.hostname or "").lower()
    segments = [segment for segment in parts.path.split("/") if segment]
    if segments[:1] == ["s"]:
        segments = segments[1:]
    if not segments or segments[0].lower() in _RESERVED or segments[0].startswith("+"):
        return None
    name = segments[0]
    if not _NAME.match(name):
        return None
    origin = PUBLIC_ORIGIN if host in TELEGRAM_HOSTS else f"{parts.scheme}://{parts.netloc}"
    return ChannelRef(name, origin)


def count(value: str | None) -> int | None:
    """``1.53M`` → 1530000, ``9 014 913`` → 9014913 (counters of the preview)."""
    if not value:
        return None
    cleaned = re.sub(r"[\s  ]", "", value)
    match = _COUNT.match(cleaned)
    if match is None:
        return None
    number = float(match.group(1).replace(",", "."))
    return round(number * _MULTIPLIER[match.group(2).upper()])


def parse_channel_page(text: str) -> dict[str, Any]:
    """``t.me/<name>``: title, description, photo and the exact subscriber count."""
    root = parse(text)
    meta = {
        node.get("property") or node.get("name") or "": node.get("content") or ""
        for node in root.find_all("meta")
    }
    info: dict[str, Any] = {
        "title": meta.get("og:title") or None,
        "description": (meta.get("og:description") or "").strip() or None,
        "photo": meta.get("og:image") or None,
    }
    extra = root.find(cls="tgme_page_extra")
    if extra is not None:
        text_value = extra.text()
        info["extra"] = text_value
        number = re.match(r"^([\d\s  ]+)\s+(subscribers?|members?)", text_value)
        if number:
            key = "subscribers" if number.group(2).startswith("subscriber") else "members"
            info[key] = count(number.group(1))
    info["verified"] = root.find(cls="verified-icon") is not None
    return info


@dataclass
class Feed:
    channel: dict[str, Any] = field(default_factory=dict)
    messages: list[dict[str, Any]] = field(default_factory=list)
    before: int | None = None
    """ID for the next, older page (``?before=``); ``None`` at the start of the channel."""


def parse_feed(text: str, page_url: str) -> Feed:
    root = parse(text)
    feed = Feed(channel=_channel_header(root, page_url))
    for node in root.find_all(cls="tgme_widget_message"):
        if node.get("data-post"):
            feed.messages.append(parse_message(node, page_url))
    feed.messages.sort(key=lambda message: int(message["id"]))
    feed.before = _before(root)
    if feed.before is not None and feed.messages and feed.before > feed.messages[0]["id"]:
        feed.before = None  # a link to a newer page is not a way back
    return feed


def shows_post(text: str, post: str) -> bool | None:
    """Whether the widget of ``post`` (``name/id``) shows a message: ``False`` when Telegram says
    that there is none, ``None`` when the page says neither. A channel that is gone, closed or
    not shown in a country has another text."""
    root = parse(text)
    for node in root.find_all(cls="tgme_widget_message"):
        if (node.get("data-post") or "").lower() == post.lower():
            return True
    error = root.find(cls="tgme_widget_message_error")
    return False if error is not None and error.text() == "Post not found" else None


def _channel_header(root: Node, page_url: str) -> dict[str, Any]:
    info = root.find(cls="tgme_channel_info")
    if info is None:
        return {}
    header: dict[str, Any] = {}
    title = info.find(cls="tgme_channel_info_header_title")
    if title is not None:
        header["title"] = title.text()
    description = info.find(cls="tgme_channel_info_description")
    if description is not None:
        header["description"] = description.text()
        header["description_html"] = sanitize(description)
    photo = info.find(cls="tgme_page_photo_image")
    image = photo.find("img") if photo is not None else None
    if image is not None and image.get("src"):
        header["photo"] = urljoin(page_url, image.get("src") or "")
    counters = {}
    for counter in info.find_all(cls="tgme_channel_info_counter"):
        value, kind = counter.find(cls="counter_value"), counter.find(cls="counter_type")
        if value is not None and kind is not None:
            counters[kind.text()] = value.text()
    if counters:
        header["counters"] = counters
        if "subscribers" in counters:
            header["subscribers_approx"] = count(counters["subscribers"])
    header["verified"] = info.find(cls="verified-icon") is not None
    return header


def _before(root: Node) -> int | None:
    more = root.find("a", "tme_messages_more")
    if more is not None and (more.get("data-before") or "").isdigit():
        return int(more.get("data-before") or 0)
    for link in root.find_all("link"):
        if link.get("rel") == "prev":
            query = dict(parse_qsl(urlsplit(link.get("href") or "").query))
            if query.get("before", "").isdigit():
                return int(query["before"])
    return None


def parse_message(node: Node, page_url: str) -> dict[str, Any]:
    post = node.get("data-post") or ""
    _, _, number = post.rpartition("/")
    message: dict[str, Any] = {
        "id": int(number) if number.isdigit() else 0,
        "post": post,
        "url": f"{PUBLIC_ORIGIN}/{post}",
        "service": node.has_class("service_message"),
    }

    def own(tag: str | None = None, cls: str | None = None) -> list[Node]:
        """Elements of this message, not of a quoted reply or a link preview."""
        return [
            found
            for found in node.find_all(tag, cls)
            if not found.inside("tgme_widget_message_reply", node)
            and not found.inside("tgme_widget_message_link_preview", node)
        ]

    date = node.find(cls="tgme_widget_message_date")
    time_node = date.find("time") if date is not None else None
    message["date"] = time_node.get("datetime") if time_node is not None else None
    owner = node.find(cls="tgme_widget_message_owner_name")
    message["author"] = owner.text() if owner is not None else None
    signature = node.find(cls="tgme_widget_message_from_author")
    message["signature"] = signature.text() if signature is not None else None
    views = node.find(cls="tgme_widget_message_views")
    message["views"] = views.text() if views is not None else None
    message["views_count"] = count(message["views"])
    meta = node.find(cls="tgme_widget_message_meta")
    message["edited"] = meta is not None and "edited" in meta.text().lower()

    texts = [
        t
        for t in own(cls="tgme_widget_message_text")
        if not t.inside("tgme_widget_message_poll", node)
    ]
    if texts:
        message["text"] = texts[0].text()
        message["html"] = sanitize(texts[0])
    else:
        message["text"], message["html"] = "", ""

    forwarded = node.find(cls="tgme_widget_message_forwarded_from")
    if forwarded is not None:
        link = forwarded.find("a")
        source = forwarded.find(cls="tgme_widget_message_forwarded_from_name") or link
        message["forwarded_from"] = {
            "name": (source or forwarded).text().removeprefix("Forwarded from").strip(),
            "url": link.get("href") if link is not None else None,
        }
    reply = node.find("a", "tgme_widget_message_reply")
    if reply is not None:
        href = reply.get("href") or ""
        tail = href.rstrip("/").rsplit("/", 1)[-1]
        author = reply.find(cls="tgme_widget_message_author_name")
        quoted = reply.find(cls="tgme_widget_message_metatext")
        message["reply_to"] = {
            "id": int(tail) if tail.isdigit() else None,
            "url": href or None,
            "author": author.text() if author is not None else None,
            "text": quoted.text() if quoted is not None else None,
        }

    media, unavailable = _media(own, page_url)
    message["media"] = media
    message["unavailable_media"] = unavailable

    preview = node.find("a", "tgme_widget_message_link_preview")
    if preview is not None:
        image = preview.find(cls="link_preview_image") or preview.find(
            cls="link_preview_right_image"
        )
        urls = image.css_urls() if image is not None else []
        message["link_preview"] = {
            "url": preview.get("href"),
            "site_name": _text_of(preview, "link_preview_site_name"),
            "title": _text_of(preview, "link_preview_title"),
            "description": _text_of(preview, "link_preview_description"),
            "image": urljoin(page_url, urls[0]) if urls else None,
        }
    poll = node.find(cls="tgme_widget_message_poll")
    if poll is not None:
        message["poll"] = {
            "question": _text_of(poll, "tgme_widget_message_poll_question"),
            "type": _text_of(poll, "tgme_widget_message_poll_type"),
            "options": [
                {
                    "text": _text_of(option, "tgme_widget_message_poll_option_text"),
                    "percent": _text_of(option, "tgme_widget_message_poll_option_percent"),
                }
                for option in poll.find_all(cls="tgme_widget_message_poll_option")
            ],
        }
    return message


def _media(own: Any, page_url: str) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    media: list[dict[str, Any]] = []
    unavailable: list[dict[str, Any]] = []
    for wrap in own("a", "tgme_widget_message_photo_wrap"):
        urls = wrap.css_urls()
        if urls:
            media.append({"type": "photo", "url": urljoin(page_url, urls[0])})
    for player_class, kind in (
        ("tgme_widget_message_video_player", "video"),
        ("tgme_widget_message_roundvideo_player", "round_video"),
    ):
        for player in own(cls=player_class):
            video = player.find("video")
            thumb = player.find(cls="tgme_widget_message_video_thumb") or player.find(
                cls="tgme_widget_message_roundvideo_thumb"
            )
            thumb_urls = thumb.css_urls() if thumb is not None else []
            item: dict[str, Any] = {
                "type": kind,
                "thumbnail": urljoin(page_url, thumb_urls[0]) if thumb_urls else None,
            }
            duration = player.find(cls="message_video_duration")
            if duration is not None:
                item["duration"] = duration.text()
            if video is not None and video.get("src"):
                media.append({**item, "url": urljoin(page_url, video.get("src") or "")})
            else:
                label = player.find(cls="message_media_not_supported_label")
                unavailable.append({**item, "label": label.text() if label is not None else None})
    for audio in own("audio", "tgme_widget_message_voice"):
        if audio.get("src"):
            media.append({"type": "voice", "url": urljoin(page_url, audio.get("src") or "")})
    for sticker_class in STICKERS:
        for sticker in own(cls=sticker_class):
            source = _sticker_source(sticker)
            if source:
                media.append({"type": "sticker", "url": urljoin(page_url, source)})
            else:
                unavailable.append({"type": "sticker"})
    for document in own(cls="tgme_widget_message_document"):
        unavailable.append(
            {
                "type": "document",
                "title": _text_of(document, "tgme_widget_message_document_title"),
                "extra": _text_of(document, "tgme_widget_message_document_extra"),
            }
        )
    covered = {id(player) for player in own(cls="tgme_widget_message_video_player")}
    covered |= {id(player) for player in own(cls="tgme_widget_message_roundvideo_player")}
    for label in own(cls="message_media_not_supported"):
        if _is_hidden(label):
            continue
        parent = label.parent
        inside_player = False
        while parent is not None:
            if id(parent) in covered:
                inside_player = True
                break
            parent = parent.parent
        if not inside_player:
            text = label.find(cls="message_media_not_supported_label")
            unavailable.append(
                {"type": "unsupported", "label": text.text() if text is not None else None}
            )
    return media, unavailable


def _sticker_source(sticker: Node) -> str | None:
    """The file of a sticker: WebP, an animated one (``.tgs``) or a video. The preview also has
    its outline as a ``data:`` address, which is not the sticker."""
    video = sticker.find("video")
    sources = [
        sticker.get("data-webp"),
        *(
            one.get("srcset")
            for one in sticker.find_all("source")
            if one.get("type") == "application/x-tgsticker"
        ),
        video.get("src") if video is not None else None,
        sticker.get("src"),
        *sticker.css_urls(),
    ]
    return next((one for one in sources if one and not one.startswith("data:")), None)


def _is_hidden(block: Node) -> bool:
    """Whether a "not supported" block says nothing about its message. Telegram puts one into
    every post with custom emoji or a sticker, in ``media_not_supported_cont``, which its style
    hides. Its script shows the block, with the class ``media_not_supported`` on an element
    around it, when a browser cannot draw them."""
    hidden = False
    node: Node | None = block
    while node is not None:
        if node.has_class("media_not_supported"):
            return False
        hidden = hidden or node.has_class("media_not_supported_cont")
        node = node.parent
    return hidden


def _text_of(node: Node, cls: str) -> str | None:
    found = node.find(cls=cls)
    return found.text() if found is not None else None
