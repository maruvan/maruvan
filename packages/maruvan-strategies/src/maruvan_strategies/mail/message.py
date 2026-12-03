"""Headers, text and attachments of one message, for its entity.

Mail in archives is often broken: unknown charsets, malformed headers and dates, missing
``Message-ID``. Parsing never fails a message: what can be read is kept, the rest is
reported in ``error`` and ``defects``. The message itself is saved as it was in any case.
"""

from __future__ import annotations

import datetime as dt
import mimetypes
import re
from collections.abc import Iterator
from dataclasses import dataclass, field
from email import policy
from email.header import decode_header, make_header
from email.message import EmailMessage, Message
from email.parser import BytesParser
from email.utils import getaddresses, parsedate_to_datetime
from typing import Any

from ..htmlparse import parse_html
from ..htmltree import parse as parse_tree
from ..htmltree import sanitize

MAX_PARSE_BYTES = 64 * 1024 * 1024
"""Larger messages are indexed by their headers only."""
MAX_HEADER_BYTES = 1024 * 1024
MAX_TEXT = 100_000
MAX_HTML = 200_000
ADDRESS_FIELDS = ("from", "to", "cc", "bcc", "reply-to", "sender")
_MESSAGE_ID = re.compile(r"<([^<>\s]+)>")


@dataclass
class Attachment:
    name: str
    mime: str
    data: bytes
    inline: bool


@dataclass
class ParsedMessage:
    subject: str | None = None
    date: str | None = None
    message_id: str | None = None
    in_reply_to: str | None = None
    references: list[str] = field(default_factory=list)
    addresses: dict[str, list[dict[str, str | None]]] = field(default_factory=dict)
    labels: list[str] = field(default_factory=list)
    gmail_thread: str | None = None
    text: str | None = None
    html: str | None = None
    attachments: list[Attachment] = field(default_factory=list)
    defects: int = 0
    headers_only: bool = False
    error: str | None = None

    @property
    def author(self) -> dict[str, str | None] | None:
        found = self.addresses.get("from") or self.addresses.get("sender")
        if not found:
            return None
        first = found[0]
        return {"native_id": first.get("address"), "name": first.get("name")}


def parse_message(data: bytes, *, headers_only: bool = False) -> ParsedMessage:
    """Read what an entity needs from the bytes of a message."""
    if headers_only:
        data = header_block(data)
    try:
        msg = BytesParser(policy=policy.default).parsebytes(data, headersonly=headers_only)
    except Exception as exc:  # the parser is lenient; this is a last resort
        return ParsedMessage(error=f"{type(exc).__name__}: {exc}", headers_only=headers_only)
    result = ParsedMessage(headers_only=headers_only)
    try:
        _read_headers(msg, result)
        if not headers_only and isinstance(msg, EmailMessage):
            _read_body(msg, result)
    except Exception as exc:  # a broken part must not lose the message
        result.error = f"{type(exc).__name__}: {exc}"
    result.defects = _count_defects(msg)
    return result


def header_block(data: bytes) -> bytes:
    """The header section of a message, for messages too large to parse in full."""
    head = data[:MAX_HEADER_BYTES]
    for separator in (b"\r\n\r\n", b"\n\n"):
        end = head.find(separator)
        if end >= 0:
            return head[: end + len(separator)]
    return head


def header(msg: Message, name: str) -> str | None:
    """A header as text, decoded; ``None`` when it is missing or unreadable."""
    try:
        value = msg.get(name)
        if value is not None:
            return _one_line(str(value)) or None
    except Exception:  # malformed values make the default policy raise
        pass
    for key, raw in msg.raw_items():
        if key.lower() == name.lower():
            try:
                return _one_line(str(make_header(decode_header(str(raw))))) or None
            except Exception:
                return _one_line(str(raw)) or None
    return None


def iso_date(value: str | None) -> str | None:
    """A ``Date`` header as an ISO 8601 UTC timestamp, or ``None`` when it cannot be read."""
    if not value:
        return None
    try:
        moment = parsedate_to_datetime(value)
    except (TypeError, ValueError, IndexError, OverflowError):
        return None
    if moment.tzinfo is None:  # "-0000": the zone is unknown, the time is taken as UTC
        moment = moment.replace(tzinfo=dt.UTC)
    try:
        return moment.astimezone(dt.UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    except (OverflowError, ValueError):
        return None


def message_ids(value: str | None) -> list[str]:
    if not value:
        return []
    found = _MESSAGE_ID.findall(value)
    if found:
        return list(dict.fromkeys(found))
    bare = value.strip()
    return [bare] if bare and " " not in bare else []


def _read_headers(msg: Message, result: ParsedMessage) -> None:
    result.subject = header(msg, "subject")
    result.date = iso_date(header(msg, "date"))
    ids = message_ids(header(msg, "message-id"))
    result.message_id = ids[0] if ids else None
    reply = message_ids(header(msg, "in-reply-to"))
    result.in_reply_to = reply[0] if reply else None
    result.references = message_ids(header(msg, "references"))
    for name in ADDRESS_FIELDS:
        value = header(msg, name)
        if value:
            pairs = getaddresses([value])
            found = [
                {"name": person or None, "address": address or None}
                for person, address in pairs
                if person or address
            ]
            if found:
                result.addresses[name.replace("-", "_")] = found
    labels = header(msg, "x-gmail-labels")
    if labels:
        result.labels = [label.strip() for label in labels.split(",") if label.strip()]
    result.gmail_thread = header(msg, "x-gm-thrid")


def _read_body(msg: EmailMessage, result: ParsedMessage) -> None:
    plain = msg.get_body(preferencelist=("plain",))
    html_part = msg.get_body(preferencelist=("html",))
    if html_part is not None and html_part.get_content_type() != "text/html":
        html_part = None
    if plain is not None and plain.get_content_type() != "text/plain":
        plain = None
    html = _text_of(html_part) if html_part is not None else None
    if plain is not None:
        result.text = _text_of(plain)[:MAX_TEXT] or None
    elif html:
        result.text = parse_html(html, "").text[:MAX_TEXT] or None
    if html:
        try:
            result.html = sanitize(parse_tree(html))[:MAX_HTML] or None
        except Exception:  # broken markup: the text above is enough
            result.html = None
    bodies = {id(part) for part in (plain, html_part) if part is not None}
    for n, part in enumerate(_leaves(msg), start=1):
        if id(part) in bodies:
            continue
        found = _attachment(part, n)
        if found is not None:
            result.attachments.append(found)


def _leaves(part: Message) -> Iterator[Message]:
    """Leaf parts in order; an attached message is one leaf."""
    if part.get_content_type() == "message/rfc822":
        yield part
        return
    if part.is_multipart():
        payload = part.get_payload()
        if isinstance(payload, list):
            for sub in payload:
                if isinstance(sub, Message):
                    yield from _leaves(sub)
        return
    yield part


def _attachment(part: Message, n: int) -> Attachment | None:
    mime = part.get_content_type()
    disposition = part.get_content_disposition()
    try:
        name = part.get_filename()
    except Exception:
        name = None
    if mime.startswith("text/") and not name and disposition != "attachment":
        return None  # one more body part, such as a footer added by a list
    if mime == "message/rfc822":
        inner = part.get_payload(0) if part.is_multipart() else None
        try:
            data = inner.as_bytes(policy=policy.compat32) if isinstance(inner, Message) else b""
        except Exception:
            data = b""
        default = "message.eml"
    else:
        try:
            payload = part.get_payload(decode=True)
        except Exception:
            payload = None
        data = payload if isinstance(payload, bytes) else b""
        default = f"attachment-{n}{mimetypes.guess_extension(mime) or '.bin'}"
    return Attachment(
        name=_one_line(name) if name else default,
        mime=mime,
        data=data,
        inline=disposition == "inline",
    )


def _text_of(part: Message) -> str:
    try:
        content = part.get_content()  # type: ignore[attr-defined]
        if isinstance(content, str):
            return content
    except Exception:  # unknown charset or broken transfer encoding
        pass
    payload = part.get_payload(decode=True)
    if not isinstance(payload, bytes):
        return ""
    charset = part.get_content_charset() or "utf-8"
    try:
        return payload.decode(charset, errors="replace")
    except LookupError:
        return payload.decode("utf-8", errors="replace")


def _count_defects(msg: Message) -> int:
    total = 0
    for part in msg.walk():
        total += len(getattr(part, "defects", ()))
    return total


def _one_line(value: str) -> str:
    return " ".join(value.split())


def summary(parsed: ParsedMessage) -> dict[str, Any]:
    """Headers of a message for ``extra`` of its entity."""
    extra: dict[str, Any] = {key: value for key, value in parsed.addresses.items()}
    if parsed.message_id:
        extra["message_id"] = parsed.message_id
    if parsed.in_reply_to:
        extra["in_reply_to"] = parsed.in_reply_to
    if parsed.references:
        extra["references"] = parsed.references
    if parsed.labels:
        extra["labels"] = parsed.labels
    if parsed.gmail_thread:
        extra["gmail_thread_id"] = parsed.gmail_thread
    if parsed.defects:
        extra["defects"] = parsed.defects
    if parsed.headers_only:
        extra["headers_only"] = True
    if parsed.error:
        extra["parse_error"] = parsed.error
    return extra


__all__ = [
    "MAX_PARSE_BYTES",
    "Attachment",
    "ParsedMessage",
    "header",
    "header_block",
    "iso_date",
    "message_ids",
    "parse_message",
    "summary",
]
