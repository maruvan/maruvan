"""Mirrors of a website as HTTrack and wget leave them on a disk (FR-IMP-07).

Those of wget have the names that wget 1.25 gave the files of a local server. The cache of HTTrack
is written as its documentation describes it: the headers are in the local header of an entry of
the ZIP file and not in the list at its end.
"""

from __future__ import annotations

import struct
import zlib
from pathlib import Path

HOST = "example.org"
SITE = f"https://{HOST}"
WHEN = "Sat, 12 Feb 2022 13:42:11 GMT"
SECRET = "sid=0123456789abcdef"
PNG = b"\x89PNG\r\n\x1a\n" + b"\0" * 40
PDF = b"%PDF-1.4 report"


def saved_page(address: str, title: str, text: str, charset: str = "utf-8") -> bytes:
    """A page after HTTrack changed it."""
    return (
        f'<!DOCTYPE html>\n<html lang="ru">\n<!-- Mirrored from {address} by HTTrack Website '
        f"Copier/3.x [XR&CO'2014], {WHEN} -->\n<head><title>{title}</title></head>"
        f"<body><p>{text}</p></body></html>\n"
    ).encode(charset)


def _made(title: str) -> bytes:
    """A page of HTTrack itself."""
    return (
        "<HTML>\n<!-- Created by HTTrack Website Copier/3.49-2 [XR&CO'2014] -->\n"
        f'<HEAD><TITLE>{title}</TITLE></HEAD><BODY><A HREF="index.html">{title}</A></BODY></HTML>'
    ).encode()


FILES: dict[str, bytes] = {
    "index.html": _made("Local index - HTTrack Website Copier"),
    "backblue.gif": b"GIF89a",
    "fade.gif": b"GIF89a",
    "cookies.txt": f"{HOST}\tTRUE\t/\tFALSE\t1999999999\t{SECRET}\n".encode(),
    "hts-log.txt": (
        f"HTTrack3.49-4+libhtsjava.so.2 launched on Sat, 12 Feb 2022 13:42:11 at {SITE}/ +*.png\n"
        f"(httrack {SITE}/ -O mirror -P user:{SECRET}@proxy:8080 )\n"
    ).encode(),
    f"{HOST}/index.html": saved_page(f"{HOST}/", "Главная", "Цапли озера"),
    f"{HOST}/news/index2d3f.html": saved_page(f"{HOST}/news/?p=2", "Новости", "Вторая страница"),
    f"{HOST}/old.html": saved_page(f"{HOST}/old.php", "Старое", "Кириллица", "cp1251"),
    f"{HOST}/gone.html": b"<html><title>404 Not Found</title></html>",
    f"{HOST}/moved.html": _made("Page has moved"),
    f"{HOST}/docs/report.pdf": PDF,
    f"{HOST}/img/logo.png": PNG,
}
ENTRIES: list[tuple[str, int, str, str]] = [
    ("/", 200, "text/html", "index.html"),
    ("/robots.txt", 404, "text/html", ""),
    ("/news/?p=2", 200, "text/html", "news/index2d3f.html"),
    ("/old.php", 200, "text/html; charset=windows-1251", "old.html"),
    ("/gone.html", 404, "text/html", "gone.html"),
    ("/moved.html", 301, "text/html", "moved.html"),
    ("/docs/report.pdf", 200, "application/pdf", "docs/report.pdf"),
    ("/img/logo.png", 200, "image/png", "img/logo.png"),
]


def cache_zip(
    entries: list[tuple[str, int, str, str]], before: str = "", addr: str = SITE
) -> bytes:
    """``hts-cache/new.zip``. ``before``: the folders of the computer that an old version writes
    before the name of a file."""
    body, listed = b"", b""
    for path, status, mime, file in entries:
        name = f"{addr if '://' in addr else 'http://' + addr}{path}".encode()
        kind, _, charset = mime.partition("; charset=")
        content = b"<html>as the site sent it</html>" if kind == "text/html" else b""
        headers = "".join(
            f"{field}: {value}\r\n"
            for field, value in (
                ("X-In-Cache", int(bool(content))),
                ("X-StatusCode", status),
                ("X-StatusMessage", "OK"),
                ("X-Size", len(content)),
                ("Content-Type", kind),
                ("X-Charset", charset),
                ("Last-Modified", WHEN),
                ("X-Addr", addr),
                ("X-Fil", path),
                ("X-Save", f"{before}{HOST}/{file}" if file else ""),
            )
            if value != ""
        )
        extra = f"HTTP/1.1 {status} OK\r\n{headers}".encode()
        fields = (20, 0, 0, 0, 0x5421, zlib.crc32(content), len(content), len(content), len(name))
        listed += struct.pack("<4s6H3L5H2L", b"PK\x01\x02", 20, *fields, 0, 0, 0, 0, 0, len(body))
        listed += name
        body += (
            struct.pack("<4s5H3L2H", b"PK\x03\x04", *fields, len(extra)) + name + extra + content
        )
    end = (0, 0, len(entries), len(entries), len(listed), len(body), 0)
    return body + listed + struct.pack("<4s4H2LH", b"PK\x05\x06", *end)


def cache_table(entries: list[tuple[str, int, str, str]], before: str = "") -> bytes:
    """``hts-cache/new.txt``."""
    lines = [
        "date\tsize'/'remotesize\tflags\tstatuscode\tstatus\tMIME\tEtag|Date\tURL\tlocalfile\t"
    ]
    lines += [
        f"13:42:11\t32/32\t---M--\t{status}\tadded ('OK')\t{mime.partition(';')[0]}"
        f"\tdate:{WHEN.replace(' ', '%20')}\t{SITE}{path}\t{before}{HOST}/{file}\t(from {SITE}/)"
        for path, status, mime, file in entries
    ]
    return "\n".join(lines).encode() + b"\n"


def write_files(folder: Path, files: dict[str, bytes]) -> Path:
    for name, content in files.items():
        path = folder / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
    return folder


def httrack_mirror(folder: Path, *, before: str = "") -> Path:
    cache = {
        "hts-cache/new.zip": cache_zip(ENTRIES, before),
        "hts-cache/new.txt": cache_table(ENTRIES, before),
        "hts-cache/old.zip": b"PK",
        "hts-cache/doit.log": f"-P user:{SECRET}@proxy:8080\n".encode(),
    }
    return write_files(folder, FILES | cache)


HOME = (
    '<!doctype html><html lang="en"><title>Herons</title><a href="news/index.html">News</a></html>'
)
WGET: dict[str, bytes] = {
    f"{HOST}/index.html": HOME.encode(),
    f"{HOST}/index.html.orig": HOME.replace("news/index.html", "/news/").encode(),
    f"{HOST}/news/index.html": b"<title>News</title><p>Two nests",
    f"{HOST}/news/index.html?p=2.html": b"<title>News, page 2</title>",
    f"{HOST}/view.php.html": b"<title>View</title>",
    f"{HOST}/docs/r.pdf": PDF,
    f"{HOST}/style.css": b"body{}",
    "cdn.example.net:8080/a.js": b"<!-- script",
    "cookies.txt": SECRET.encode(),
    "wget-log": SECRET.encode(),
    ".wget-hsts": SECRET.encode(),
}
"""``wget -m -p -H -E -k -K``."""
