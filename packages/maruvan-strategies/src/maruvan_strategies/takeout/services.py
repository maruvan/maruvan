"""Services of a Google Takeout export and the metadata files of Google Photos.

Takeout names its top folders in the language of the account (``Google Photos`` or
``Google Фото``), so the known names of both languages map to one service id. Unknown folders
keep a slug of their name.

Google Photos puts a JSON file next to each photo or video: ``IMG_1.jpg.json`` in older
exports, ``IMG_1.jpg.supplemental-metadata.json`` since 2024, cut to fit a name limit
(``….supplemental-metad.json``). The JSON's ``title`` is the media file name, which pairs them
more reliably than the cut name does.
"""

from __future__ import annotations

import datetime as dt
import json
import re
from dataclasses import dataclass, field
from typing import Any

SERVICES: dict[str, tuple[str, ...]] = {
    "photos": ("google photos", "google фото"),
    "drive": ("drive", "google drive", "диск", "google диск"),
    "mail": ("mail", "gmail", "почта"),
    "youtube": ("youtube and youtube music", "youtube и youtube music", "youtube"),
    "blogger": ("blogger",),
    "calendar": ("calendar", "календарь"),
    "contacts": ("contacts", "контакты"),
    "keep": ("keep", "google keep"),
    "chrome": ("chrome",),
    "maps": ("maps", "карты", "maps (your places)", "карты (ваши места)"),
    "location": ("location history", "location history (timeline)", "история местоположений"),
    "fit": ("fit", "google fit"),
    "tasks": ("tasks", "задачи"),
}
_BY_NAME = {name: service for service, names in SERVICES.items() for name in names}
MEDIA_KINDS = ("image/", "video/")


def service_of(folder: str) -> str:
    """Service id of a top folder of ``Takeout/``."""
    known = _BY_NAME.get(folder.strip().lower())
    if known:
        return known
    slug = re.sub(r"[\W_]+", "-", folder.lower()).strip("-")
    return slug or "other"


def split_path(path: str) -> tuple[str, str]:
    """``(service folder, path inside it)`` of a member path; ``Takeout/`` is the root."""
    parts = path.split("/")
    if parts[0].lower() == "takeout" and len(parts) > 1:
        parts = parts[1:]
    if len(parts) == 1:
        return "", parts[0]
    return parts[0], "/".join(parts[1:])


def is_sidecar_name(name: str) -> bool:
    """A JSON next to a media file; ``metadata.json`` of an album is not one."""
    lower = name.lower()
    return (
        lower.endswith(".json")
        and lower not in ("metadata.json", "метаданные.json")
        and ("." in lower[: -len(".json")])
    )


@dataclass
class PhotoMeta:
    """What Google Photos keeps about one photo or video."""

    title: str
    description: str | None = None
    taken_at: str | None = None
    created_at: str | None = None
    geo: dict[str, float] | None = None
    people: list[str] = field(default_factory=list)
    url: str | None = None
    views: int | None = None


def parse_photo_meta(data: Any) -> PhotoMeta | None:
    """The metadata of a media sidecar, or ``None`` if the JSON is not one."""
    if not isinstance(data, dict) or not isinstance(data.get("title"), str):
        return None
    if "photoTakenTime" not in data and "creationTime" not in data:
        return None
    geo = _geo(data.get("geoData")) or _geo(data.get("geoDataExif"))
    people = [
        str(person["name"])
        for person in data.get("people") or []
        if isinstance(person, dict) and person.get("name")
    ]
    views = data.get("imageViews")
    return PhotoMeta(
        title=data["title"],
        description=str(data["description"]) if data.get("description") else None,
        taken_at=_timestamp(data.get("photoTakenTime")),
        created_at=_timestamp(data.get("creationTime")),
        geo=geo,
        people=people,
        url=str(data["url"]) if data.get("url") else None,
        views=int(views) if isinstance(views, str | int) and str(views).isdigit() else None,
    )


def parse_json(raw: bytes) -> Any:
    try:
        return json.loads(raw.decode("utf-8-sig"))
    except (UnicodeDecodeError, ValueError):
        return None


def _timestamp(value: Any) -> str | None:
    if not isinstance(value, dict):
        return None
    seconds = str(value.get("timestamp") or "")
    if not seconds.isdigit() or seconds == "0":
        return None
    moment = dt.datetime.fromtimestamp(int(seconds), tz=dt.UTC)
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


def _geo(value: Any) -> dict[str, float] | None:
    """Coordinates, or ``None`` for the zeros Google writes when there are none."""
    if not isinstance(value, dict):
        return None
    try:
        latitude = float(value.get("latitude") or 0)
        longitude = float(value.get("longitude") or 0)
        altitude = float(value.get("altitude") or 0)
    except (TypeError, ValueError):
        return None
    if latitude == 0 and longitude == 0:
        return None
    geo = {"latitude": latitude, "longitude": longitude}
    if altitude:
        geo["altitude"] = altitude
    return geo


__all__ = [
    "MEDIA_KINDS",
    "SERVICES",
    "PhotoMeta",
    "is_sidecar_name",
    "parse_json",
    "parse_photo_meta",
    "service_of",
    "split_path",
]
