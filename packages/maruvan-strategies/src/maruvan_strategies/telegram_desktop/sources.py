"""Where an export of Telegram Desktop is: a folder, its JSON file, or a ZIP file with the folder
(FR-IMP-03, FR-IMP-09).

The chats are read from a file on the disk, in any order, so the JSON of a ZIP file is unpacked
once. The files that the messages name are read from the ZIP file itself.
"""

from __future__ import annotations

import shutil
import tempfile
import unicodedata
import zipfile
import zlib
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import IO

from maruvan_core.errors import UsageError

from ..takeout.archive import safe_member_path
from .export import CHUNK, DamagedExport, chats_in

RESULT = "result.json"
HTML_PAGES = ("messages.html", "export_results.html")
"""What the same export has when only HTML was chosen."""
SPACE_MARGIN = 1_000_000_000
"""Free space kept on the disk besides the files themselves (FR-JOB-09)."""
MAX_FOLDERS = 2
"""An export lies in a ZIP file below this many folders at most: a capture package has one too,
deeper (``data/raw/telegram_desktop/``)."""
ENCODINGS = ("utf-8", "cp866", "cp1251")
"""Of the names in ZIP files that do not say it: those of macOS, and of Windows in Russian."""
DAMAGED = (zipfile.BadZipFile, zlib.error, EOFError, OSError, NotImplementedError, RuntimeError)
"""What reading a file of a ZIP file ends with; the last two are of a compression or a password."""
NO_JSON = (
    "has only the HTML pages of a Telegram export: export it again in Telegram Desktop with the "
    "format “Machine-readable JSON”"
)


class Export:
    """An export: the JSON file on the disk, and the files that the messages name."""

    def __init__(self, file: Path) -> None:
        self.file = file
        self.archive: Path | None = None
        """The ZIP file that has the export."""

    def size_of(self, source: str) -> int | None:
        """The size of a file by the path that a message names; ``None`` when it is not there.
        Nothing outside the export is taken, whatever the path or a link in the folder says."""
        path = self._inside(source)
        return path.stat().st_size if path is not None else None

    def open(self, source: str) -> IO[bytes] | None:
        path = self._inside(source)
        try:
            return path.open("rb") if path is not None else None
        except OSError:
            return None

    def _inside(self, source: str) -> Path | None:
        name = safe_member_path(source)
        if name is None:
            return None
        folder = self.file.parent
        path = folder / name
        try:
            inside = path.resolve().is_relative_to(folder.resolve())
            return path if inside and path.is_file() else None
        except (OSError, ValueError):
            return None


class PackedExport(Export):
    """An export in a ZIP file; ``file`` is the unpacked copy of its JSON."""

    def __init__(self, file: Path, archive: Path, opened: zipfile.ZipFile, folder: str) -> None:
        super().__init__(file)
        self.archive = archive
        self.opened = opened
        self.members: dict[str, zipfile.ZipInfo] = {}
        others: dict[str, zipfile.ZipInfo] = {}
        depth = folder.count("/")
        for info in opened.infolist():
            names = _names(info)
            if names and names[0].startswith(folder):
                for n, name in enumerate(names):
                    inside = name.split("/", depth)[-1]  # the folder has other letters there too
                    (others if n else self.members).setdefault(_composed(inside), info)
        self.members = others | self.members

    def size_of(self, source: str) -> int | None:
        info = self._member(source)
        return info.file_size if info is not None else None

    def open(self, source: str) -> IO[bytes] | None:
        info = self._member(source)
        try:
            return self.opened.open(info) if info is not None else None
        except DAMAGED:
            return None

    def _member(self, source: str) -> zipfile.ZipInfo | None:
        name = safe_member_path(source)
        return self.members.get(_composed(name)) if name is not None else None


def has_export(path: Path) -> bool:
    """Whether there is an export at ``path``: a folder, the JSON file itself or a ZIP file. An
    export that has only HTML is an error that says what to do."""
    if path.is_file() and zipfile.is_zipfile(path):
        try:
            with zipfile.ZipFile(path) as archive:
                found = _result_in(archive, path)
                if found is None:
                    return False
                with archive.open(found) as stream:
                    return next(chats_in(stream, found.file_size), None) is not None
        except DAMAGED:
            return False
    file = path / RESULT if path.is_dir() else path
    if file.suffix.lower() == ".json" and file.is_file():
        with file.open("rb") as stream:
            return next(chats_in(stream), None) is not None
    if path.is_dir() and any((path / name).is_file() for name in HTML_PAGES):
        raise UsageError(f"{path} {NO_JSON}")
    return False


@contextmanager
def export_at(path: Path, tmp: Path | None = None) -> Iterator[Export]:
    """The export at ``path``, and an error when there is none. The JSON of a ZIP file is in
    ``tmp``, or in a folder for temporary files, until the end of the context."""
    if path.is_file() and zipfile.is_zipfile(path):
        with tempfile.TemporaryDirectory(prefix="maruvan-", dir=tmp) as folder:
            try:
                archive = zipfile.ZipFile(path)
            except zipfile.BadZipFile as exc:
                raise DamagedExport(f"{path} is damaged: {exc}") from exc
            with archive:
                yield _unpacked(path, archive, Path(folder))
        return
    if not has_export(path):
        there = path / RESULT if path.is_dir() else path
        if there.is_file():
            raise DamagedExport(f"{there} has no chats that Telegram Desktop exported")
        raise UsageError(
            f"{path} has no {RESULT}: import.telegram_desktop takes the folder that Telegram "
            "Desktop exported with the format “Machine-readable JSON”, that file in it, or a ZIP "
            "file with the folder"
        )
    yield Export(path / RESULT if path.is_dir() else path)


def _unpacked(path: Path, archive: zipfile.ZipFile, folder: Path) -> PackedExport:
    found = _result_in(archive, path)
    if found is None:
        raise UsageError(
            f"{path} has no {RESULT} of a Telegram export, or it lies too deep: unpack the ZIP "
            "file and give the folder with it"
        )
    free = shutil.disk_usage(folder).free
    if found.file_size + SPACE_MARGIN > free:
        raise UsageError(
            f"{found.filename} in {path.name} has {found.file_size} bytes, but only {free} are "
            f"free in {folder.parent}, where it is unpacked; free some space (FR-JOB-09)"
        )
    target = folder / RESULT
    try:
        with archive.open(found) as stream, target.open("wb") as file:
            shutil.copyfileobj(stream, file, CHUNK)
    except (zipfile.BadZipFile, zlib.error, EOFError) as exc:
        raise DamagedExport(f"{found.filename} in {path} is damaged: {exc}") from exc
    except (NotImplementedError, RuntimeError) as exc:  # a compression, a password
        raise UsageError(f"{path} cannot be read ({exc}): unpack it and give the folder") from exc
    return PackedExport(target, path, archive, _names(found)[0][: -len(RESULT)])


def _result_in(archive: zipfile.ZipFile, path: Path) -> zipfile.ZipInfo | None:
    """The JSON file of the export in a ZIP file: that with the fewest folders above it."""
    found: dict[int, list[zipfile.ZipInfo]] = {}
    html = False
    for info in archive.infolist():
        names = _names(info)
        if not names:
            continue
        folders, _, last = names[0].rpartition("/")
        depth = len(folders.split("/")) if folders else 0
        if depth <= MAX_FOLDERS and not folders.startswith("__MACOSX"):
            html = html or last in HTML_PAGES
            if last == RESULT:
                found.setdefault(depth, []).append(info)
    if not found:
        if html:
            raise UsageError(f"{path} {NO_JSON}")
        return None
    nearest = found[min(found)]
    if len(nearest) > 1:
        raise UsageError(
            f"{path} has {len(nearest)} exports: unpack it and import each of its folders"
        )
    return nearest[0]


def _names(info: zipfile.ZipInfo) -> list[str]:
    """The names that a file of a ZIP file may have, the likely one first; none when it is a
    folder or would lie outside."""
    names = [info.filename]
    if not info.flag_bits & 0x800 and not info.filename.isascii():
        raw = info.filename.encode("cp437", "replace")
        for encoding in ENCODINGS:
            try:
                names.append(raw.decode(encoding))
            except UnicodeDecodeError:
                continue
    found = [] if info.is_dir() else [safe_member_path(name) for name in names]
    return [name for name in found if name is not None]


def _composed(name: str) -> str:
    """macOS writes the parts of a letter such as «й» one after another."""
    return unicodedata.normalize("NFC", name)


__all__ = ["RESULT", "Export", "PackedExport", "export_at", "has_export"]
