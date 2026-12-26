"""A fake Telegram web preview for tests: the markup follows t.me/s/ (checked in Dec 2026).

Channel ``archivetest`` has messages 1..45 with gaps (deleted messages), 20 per page.
Text is made up for the tests; media are tiny files served by the same server.
"""

from __future__ import annotations

import gzip
import html

CHANNEL = "archivetest"
MISSING = {13, 14, 30}  # deleted messages leave gaps in the IDs
IDS = [n for n in range(1, 46) if n not in MISSING]
PER_PAGE = 20
PNG = bytes.fromhex(
    "89504e470d0a1a0a0000000d4948445200000001000000010806000000"
    "1f15c4890000000d49444154789c63f8cfc0f00f0004850180848a8c210000000049454e44ae426082"
)
MP4 = b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 64
WEBP = b"RIFF\x0c\x00\x00\x00WEBPVP8L\x00\x00\x00\x00"
TGS = gzip.compress(b'{"tgs":1,"layers":[]}', mtime=0)
SECRET_TEXT = "Секретный текст канала"
EMOJI, STICKER, ANIMATED, UNSUPPORTED = 26, 27, 28, 32
"""A text with custom emoji, two stickers and a kind of message that the preview does not show."""


def _date(n: int) -> str:
    day = 1 + (n - 1) // 5  # five messages a day from 2026-03-01
    return f"2026-03-{day:02d}T{8 + n % 10:02d}:15:00+00:00"


def _not_supported(n: int, label: str, more: str = "") -> str:
    return (
        f"<div class='message_media_not_supported_wrap{more}'>"
        "<div class='message_media_not_supported'>"
        f"<div class='message_media_not_supported_label'>{label}</div>"
        f"<a href='https://t.me/{CHANNEL}/{n}' class='message_media_view_in_telegram'>"
        "VIEW IN TELEGRAM</a></div></div>"
    )


def _sticker(n: int, picture: str) -> str:
    """A sticker, with the block that a style of Telegram hides."""
    return (
        _not_supported(
            n, "This media is not supported in your browser", " media_not_supported_cont"
        )
        + f"<div class='tgme_widget_message_sticker_wrap media_supported_cont'>{picture}</div>"
    )


def _media(n: int) -> str:
    if n == STICKER:
        return _sticker(
            n,
            "<i class='tgme_widget_message_sticker js-sticker_image' style=\"background-image:"
            "url('data:image/svg+xml;base64,PHN2Zy8+');width:256px;\" "
            f"data-webp='/tgmedia/sticker-{n}.webp?token=x'>"
            "<div style='padding-top:100%'></div></i>",
        )
    if n == ANIMATED:
        return _sticker(
            n,
            "<div class='tgme_widget_message_tgsticker_wrap'>"
            "<picture class='tgme_widget_message_tgsticker js-tgsticker_image' "
            "style='width:256px;'><div style='padding-top:100%'></div>"
            "<source type='application/x-tgsticker' "
            f"srcset='/tgmedia/sticker-{n}.tgs?token=x'>"
            "<source type='image/svg+xml' srcset='data:image/svg+xml;base64,PHN2Zy8+'>"
            "<img src='data:image/svg+xml;base64,PHN2Zy8+'></picture></div>",
        )
    if n == UNSUPPORTED:  # not in media_not_supported_cont: a reader sees it
        return _not_supported(n, "This media is not supported in the widget")
    if n == 3:
        return _photo(n, 1)
    if n == 7:  # an album
        return (
            "<div class='tgme_widget_message_grouped_wrap'>"
            + _photo(n, 1)
            + _photo(n, 2)
            + "</div>"
        )
    if n == 10:
        return (
            "<a class='tgme_widget_message_video_player js-message_video_player' "
            f"href='https://t.me/{CHANNEL}/{n}'>"
            "<i class='tgme_widget_message_video_thumb' "
            f"style=\"background-image:url('/tgmedia/thumb-{n}.jpg')\"></i>"
            f"<div class='tgme_widget_message_video_wrap'><video src='/tgmedia/video-{n}.mp4' "
            "class='tgme_widget_message_video js-message_video'></video></div>"
            "<time class='message_video_duration js-message_video_duration'>0:05</time>"
            "<div class='message_media_not_supported_wrap'><div "
            "class='message_media_not_supported'>"
            "<div class='message_media_not_supported_label'>This media is not supported in your "
            "browser</div>"
            "</div></div></a>"
        )
    if n == 20:  # a large video: no source in the preview
        return (
            "<a class='tgme_widget_message_video_player blured js-message_video_player' "
            f"href='https://t.me/{CHANNEL}/{n}'>"
            "<i class='tgme_widget_message_video_thumb' "
            f"style=\"background-image:url('/tgmedia/thumb-{n}.jpg')\"></i>"
            "<div class='message_media_not_supported_wrap'><div "
            "class='message_media_not_supported'>"
            "<div class='message_media_not_supported_label'>Please open Telegram to view this "
            "post</div>"
            "</div></div></a>"
        )
    if n == 25:
        return (
            "<div class='tgme_widget_message_document_wrap'><div "
            "class='tgme_widget_message_document'>"
            "<div class='tgme_widget_message_document_title'>report.pdf</div>"
            "<div class='tgme_widget_message_document_extra'>2.1 MB</div></div></div>"
        )
    return ""


def _photo(n: int, k: int) -> str:
    return (
        "<a class='tgme_widget_message_photo_wrap 51094 1189_4600' "
        f"href='https://t.me/{CHANNEL}/{n}' "
        f"style=\"width:800px;background-image:url('/tgmedia/photo-{n}-{k}.jpg')\">"
        "<div class='tgme_widget_message_photo' style='padding-top:100%'></div></a>"
    )


def message(n: int) -> str:
    service = " service_message" if n == 1 else ""
    parts = [
        f"<div class='tgme_widget_message_wrap js-widget_message_wrap'>"
        f"<div class='tgme_widget_message text_not_supported_wrap js-widget_message{service}' "
        f"data-post='{CHANNEL}/{n}' data-view='x'>"
        "<div class='tgme_widget_message_bubble'>"
        "<div class='tgme_widget_message_author accent_color'>"
        f"<a class='tgme_widget_message_owner_name' href='https://t.me/{CHANNEL}'><span "
        "dir='auto'>Archive Test</span></a></div>"
    ]
    if n == 5:
        parts.append(
            "<div class='tgme_widget_message_forwarded_from accent_color'>Forwarded from "
            "<a class='tgme_widget_message_forwarded_from_name' href='https://t.me/othersource/77'>"
            "<span dir='auto'>Other Source</span></a></div>"
        )
    if n == 9:
        parts.append(
            f"<a class='tgme_widget_message_reply' href='https://t.me/{CHANNEL}/3'>"
            "<div class='tgme_widget_message_author accent_color'><span "
            "class='tgme_widget_message_author_name'>"
            "Archive Test</span></div><div class='tgme_widget_message_metatext "
            "js-message_reply_text'>"
            "Пост 3 с фото</div></a>"
        )
    parts.append(_media(n))
    text = f"<b>Пост {n}</b>"
    if n == 3:
        text = "Пост 3 с фото"
    if n == 2:
        text = (
            f"{SECRET_TEXT}: <i>курсив</i>, <a href='https://example.org/' target='_blank' "
            "onclick=\"return confirm('Open this link?')\">ссылка</a><br/>вторая строка"
            "<script>alert(1)</script>"
        )
    if n == 1:
        text = "Channel created"
    if n == EMOJI:  # every post with custom emoji has the block, hidden by a style of Telegram
        parts.append(
            "<div class='media_supported_cont'>"
            "<div class='tgme_widget_message_text js-message_text' dir='auto'>Сила "
            "<tg-emoji emoji-id='5388755604976186348'><i class='emoji' "
            "style=\"background-image:url('/tgmedia/emoji.png')\"><b>💪</b></i></tg-emoji>"
            "</div></div><div class='media_not_supported_cont'>"
            + _not_supported(n, "Please open Telegram to view this post")
            + "</div>"
        )
    elif n not in (33, STICKER, ANIMATED, UNSUPPORTED):
        parts.append(
            f"<div class='tgme_widget_message_text js-message_text' dir='auto'>{text}</div>"
        )
    if n == 15:
        parts.append(
            "<a class='tgme_widget_message_link_preview' href='https://example.org/article'>"
            "<div class='link_preview_site_name accent_color'>Example</div>"
            "<i class='link_preview_image' "
            "style=\"background-image:url('/tgmedia/preview-15.jpg')\"></i>"
            "<div class='link_preview_title'>Статья</div>"
            "<div class='link_preview_description'>Описание статьи</div></a>"
        )
    if n == 33:
        parts.append(
            "<div class='tgme_widget_message_poll'>"
            "<div class='tgme_widget_message_poll_question'>Что сохранить?</div>"
            "<div class='tgme_widget_message_poll_type'>Anonymous poll</div>"
            "<div class='tgme_widget_message_poll_option'><div "
            "class='tgme_widget_message_poll_option_percent'>60%</div>"
            "<div class='tgme_widget_message_poll_option_text'>Всё</div></div>"
            "<div class='tgme_widget_message_poll_option'><div "
            "class='tgme_widget_message_poll_option_percent'>40%</div>"
            "<div class='tgme_widget_message_poll_option_text'>Главное</div></div></div>"
        )
    signature = "<span class='tgme_widget_message_from_author'>Редактор</span>" if n == 40 else ""
    edited = "edited &nbsp;" if n == 12 else ""
    parts.append(
        "<div class='tgme_widget_message_footer compact js-message_footer'>"
        f"<div class='tgme_widget_message_info short js-message_info'>{signature}"
        f"<span class='tgme_widget_message_views'>{n * 100 if n < 40 else '1.2K'}</span>"
        f"<span class='copyonly'> views</span><span class='tgme_widget_message_meta'>{edited}"
        f"<a class='tgme_widget_message_date' href='https://t.me/{CHANNEL}/{n}'>"
        f"<time datetime='{_date(n)}' class='time'>08:15</time></a></span></div></div>"
        "</div></div></div>"
    )
    return "".join(parts)


def feed_page(before: int | None) -> str:
    older = [n for n in IDS if before is None or n < before]
    shown = older[-PER_PAGE:]
    head = (
        "<!DOCTYPE html><html><head><meta charset='utf-8'>"
        "<title>Archive Test – Telegram</title>"
        "<link href='/tgassets/widget.css?1' rel='stylesheet' media='screen'>"
        "<script src='/tgassets/widget.js?2'></script>"
    )
    more = ""
    if shown and shown[0] > IDS[0]:
        head += f"<link rel='prev' href='/s/{CHANNEL}?before={shown[0]}'>"
        more = (
            "<div class='tgme_widget_message_centered js-messages_more_wrap'>"
            f"<a href='/s/{CHANNEL}?before={shown[0]}' class='tme_messages_more js-messages_more' "
            f"data-before='{shown[0]}'></a></div>"
        )
    info = (
        "<div class='tgme_channel_info'><div class='tgme_channel_info_header'>"
        "<i class='tgme_page_photo_image bgcolor4'><img src='/tgmedia/avatar.jpg'></i>"
        "<div class='tgme_channel_info_header_title_wrap'><div "
        "class='tgme_channel_info_header_title'>"
        "<span dir='auto'>Archive Test</span></div></div></div>"
        "<div class='tgme_channel_info_counters'><div class='tgme_channel_info_counter'>"
        "<span class='counter_value'>1.23K</span> <span class='counter_type'>subscribers</span>"
        "</div>"
        "<div class='tgme_channel_info_counter'><span class='counter_value'>4</span> "
        "<span class='counter_type'>photos</span></div></div>"
        "<div class='tgme_channel_info_description'>Канал для <b>тестов</b> архивации</div></div>"
    )
    body = "".join(message(n) for n in shown)
    return (
        f"{head}</head><body><section class='tgme_channel_history js-message_history'>"
        f"{more}{body}</section>{info}</body></html>"
    )


def channel_page() -> str:
    return (
        "<!DOCTYPE html><html><head><meta charset='utf-8'><title>Telegram: Contact "
        "@archivetest</title>"
        "<meta property='og:title' content='Archive Test'>"
        "<meta property='og:image' content='/tgmedia/avatar.jpg'>"
        "<meta property='og:description' content='Канал для тестов архивации'>"
        "</head><body><div class='tgme_page_title' dir='auto'><span dir='auto'>Archive Test</span>"
        "</div>"
        "<div class='tgme_page_extra'>1 234 subscribers</div></body></html>"
    )


def closed_page(name: str) -> str:
    return (
        "<html><head><meta property='og:title' content='"
        + html.escape(name)
        + "'></head><body><div class='tgme_page_extra'>5 subscribers</div></body></html>"
    )


def _befores() -> list[int]:
    """``?before=`` of the older pages, in the order a capture walks them."""
    found: list[int] = []
    before: int | None = None
    while True:
        shown = [n for n in IDS if before is None or n < before][-PER_PAGE:]
        if shown[0] == IDS[0]:
            return found
        before = shown[0]
        found.append(before)


BEFORES = _befores()
