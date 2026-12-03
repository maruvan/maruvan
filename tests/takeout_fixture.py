"""Small Google Takeout exports for tests: ZIP, multi-part ZIP, TGZ and unpacked folders."""

from __future__ import annotations

import io
import json
import tarfile
import zipfile
from pathlib import Path

PHOTOS = "Takeout/Google Фото/Фото за 2024 год"
ALBUM = "Takeout/Google Фото/Поездка"
JPEG = b"\xff\xd8\xff\xe0\x00\x10JFIF" + b"\x01" * 200
JPEG_EDITED = b"\xff\xd8\xff\xe0\x00\x10JFIF" + b"\x02" * 200
MP4 = b"\x00\x00\x00\x18ftypmp42" + b"\x03" * 300
DOCX = b"PK\x03\x04 docx " * 20
MBOX = (
    b"From 1234@xxx Wed May 01 10:00:00 +0000 2024\nSubject: Hello\n\nBody\n\n"
    b"From 5678@xxx Thu May 02 10:00:00 +0000 2024\nSubject: Again\n\nBody 2\n"
)
TAKEN = 1714557600  # 2024-05-01T10:00:00Z


def sidecar(title: str, **extra: object) -> bytes:
    data = {
        "title": title,
        "description": "",
        "imageViews": "7",
        "creationTime": {"timestamp": str(TAKEN + 3600), "formatted": "1 May 2024"},
        "photoTakenTime": {"timestamp": str(TAKEN), "formatted": "1 May 2024"},
        "geoData": {"latitude": 0.0, "longitude": 0.0, "altitude": 0.0},
        "url": f"https://photos.google.com/photo/{title}",
        **extra,
    }
    return json.dumps(data, ensure_ascii=False).encode("utf-8")


def members() -> dict[str, bytes]:
    return {
        "Takeout/archive_browser.html": b"<html><body>Archive index</body></html>",
        f"{PHOTOS}/IMG_0001.JPG": JPEG,
        f"{PHOTOS}/IMG_0001.JPG.json": sidecar(
            "IMG_0001.JPG",
            description="Красная площадь",
            geoData={"latitude": 55.7539, "longitude": 37.6208, "altitude": 145.0},
            people=[{"name": "Иван"}],
        ),
        f"{PHOTOS}/IMG_0001-edited.JPG": JPEG_EDITED,
        f"{PHOTOS}/IMG_0002.MP4": MP4,
        # since 2024 the metadata file is "supplemental-metadata", cut to a name limit
        f"{PHOTOS}/IMG_0002.MP4.supplemental-metad.json": sidecar("IMG_0002.MP4"),
        f"{ALBUM}/metadata.json": json.dumps({"title": "Поездка"}).encode("utf-8"),
        f"{ALBUM}/IMG_0003.JPG": JPEG,
        "Takeout/Диск/Отчёт.docx": DOCX,
        "Takeout/Почта/Вся почта.mbox": MBOX,
        "Takeout/YouTube и YouTube Music/история/история просмотра.json": b"[]",
        "Takeout/Неизвестная служба/data.csv": b"a,b\n1,2\n",
    }


def write_zip(path: Path, files: dict[str, bytes], extra: dict[str, bytes] | None = None) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, body in {**files, **(extra or {})}.items():
            archive.writestr(name, body)
    return path


def write_parts(folder: Path, files: dict[str, bytes]) -> list[Path]:
    """A two-part export, as Takeout splits large ones."""
    names = sorted(files)
    half = len(names) // 2
    stem = "takeout-20241202T100000Z"
    return [
        write_zip(folder / f"{stem}-001.zip", {n: files[n] for n in names[:half]}),
        write_zip(folder / f"{stem}-002.zip", {n: files[n] for n in names[half:]}),
    ]


def write_tgz(path: Path, files: dict[str, bytes], *, link: bool = False) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    with tarfile.open(path, "w:gz") as archive:
        for name, body in files.items():
            info = tarfile.TarInfo(name)
            info.size = len(body)
            archive.addfile(info, io.BytesIO(body))
        if link:
            info = tarfile.TarInfo("Takeout/Диск/passwd")
            info.type = tarfile.SYMTYPE
            info.linkname = "/etc/passwd"
            archive.addfile(info)
    return path


def write_folder(root: Path, files: dict[str, bytes]) -> Path:
    for name, body in files.items():
        target = root / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(body)
    return root
