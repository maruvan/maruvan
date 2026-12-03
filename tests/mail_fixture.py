"""Small mailboxes for tests: mbox, Maildir, Thunderbird, EML, EMLX and a fake PST with readpst."""

from __future__ import annotations

import functools
import gzip
import json
import os
import sys
from email.message import EmailMessage
from email.policy import SMTP
from pathlib import Path

PDF = b"%PDF-1.4\n" + b"\x00\x01" * 100 + b"\n%%EOF\n"
PNG = b"\x89PNG\r\n\x1a\n" + b"\x02" * 64
ENVELOPE = b"From sender@example.org Wed May 01 10:00:00 2024\n"


@functools.cache
def first() -> bytes:
    msg = EmailMessage()
    msg["From"] = "Иван Петров <ivan@example.org>"
    msg["To"] = "Анна <anna@example.org>, bob@example.org"
    msg["Subject"] = "Отчёт за май"
    msg["Date"] = "Wed, 01 May 2024 13:00:00 +0300"
    msg["Message-ID"] = "<m1@example.org>"
    msg["X-Gmail-Labels"] = "Входящие,Важное"
    msg.set_content("Привет!\nFrom the start of a line\nПока\n", cte="8bit")
    return msg.as_bytes(policy=SMTP).replace(b"\r\n", b"\n")


@functools.cache
def second() -> bytes:
    msg = EmailMessage()
    msg["From"] = "anna@example.org"
    msg["To"] = "Иван Петров <ivan@example.org>"
    msg["Subject"] = "Re: Отчёт за май"
    msg["Date"] = "Thu, 02 May 2024 09:30:00 +0000"
    msg["Message-ID"] = "<m2@example.org>"
    msg["In-Reply-To"] = "<m1@example.org>"
    msg["References"] = "<m1@example.org>"
    msg.set_content("Отчёт во вложении.\n")
    msg.add_alternative("<p>Отчёт <b>во вложении</b>.</p><script>alert(1)</script>", subtype="html")
    msg.add_attachment(PDF, maintype="application", subtype="pdf", filename="Отчёт.pdf")
    msg.add_attachment(PNG, maintype="image", subtype="png", filename="logo.png")
    return msg.as_bytes(policy=SMTP).replace(b"\r\n", b"\n")


@functools.cache
def third() -> bytes:
    msg = EmailMessage()
    msg["From"] = "bob@example.org"
    msg["To"] = "anna@example.org"
    msg["Subject"] = "Re: Re: Отчёт за май"
    msg["Date"] = "not a date"
    msg["Message-ID"] = "<m3@example.org>"
    msg["In-Reply-To"] = "<m2@example.org>"
    msg["References"] = "<m1@example.org> <m2@example.org>"
    msg.set_content("<html><body><h1>Спасибо</h1><p>Получил.</p></body></html>", subtype="html")
    return msg.as_bytes(policy=SMTP).replace(b"\r\n", b"\n")


@functools.cache
def broken() -> bytes:
    """No Message-ID, an unknown charset and an unreadable date."""
    return (
        b"From: =?x-unknown?q?Strange?= <strange@example.org>\n"
        b"Subject: Broken\n"
        b"Date: 32 Foo 2024\n"
        b'Content-Type: text/plain; charset="x-unknown"\n'
        b"\n"
        b"Body in \xff\xfe an unknown charset\n"
    )


def messages() -> list[bytes]:
    return [first(), second(), third(), broken()]


def mbox_bytes(items: list[bytes], *, crlf: bool = False) -> bytes:
    """An mbox with ``>From`` quoting and an empty line after every message."""
    out = bytearray()
    for message in items:
        out += ENVELOPE
        for line in message.splitlines(keepends=True):
            out += b">" + line if line.startswith(b"From ") else line
        if not message.endswith(b"\n"):
            out += b"\n"
        out += b"\n"
    data = bytes(out)
    return data.replace(b"\n", b"\r\n") if crlf else data


def stored(message: bytes) -> bytes:
    """A message as an mbox keeps it: ``From`` lines quoted."""
    return b"".join(
        b">" + line if line.startswith(b"From ") else line
        for line in message.splitlines(keepends=True)
    )


def write_mbox(path: Path, items: list[bytes], *, gz: bool = False) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    data = mbox_bytes(items)
    path.write_bytes(gzip.compress(data) if gz else data)
    return path


def write_maildir(root: Path) -> Path:
    """Maildir++: the inbox at the top, ``.Sent`` and ``.Archive.2024`` as subfolders."""
    for folder in ("", ".Sent", ".Archive.2024"):
        for sub in ("cur", "new", "tmp"):
            (root / folder / sub).mkdir(parents=True, exist_ok=True)
    (root / "cur" / "1714557600.M1P1.host:2,RS").write_bytes(first())
    (root / "new" / "1714640000.M2P1.host").write_bytes(second())
    (root / "tmp" / "1714640001.M3P1.host").write_bytes(b"being delivered")
    (root / ".Sent" / "cur" / "1714650000.M4P1.host:2,S").write_bytes(third())
    (root / ".Archive.2024" / "cur" / "1714660000.M5P1.host:2,S").write_bytes(first())
    (root / "dovecot-uidlist").write_bytes(b"3 V1 N4\n")
    return root


def write_thunderbird(root: Path) -> Path:
    """``Local Folders``: mbox files without extensions, ``.sbd`` subfolders, ``.msf`` indexes."""
    write_mbox(root / "Inbox", [first(), second()])
    (root / "Inbox.msf").write_bytes(b'// <!-- <mdb:mork:z v="1.4"/> -->\n')
    write_mbox(root / "Inbox.sbd" / "Work", [third()])
    (root / "Inbox.sbd" / "Work.msf").write_bytes(b"// mork\n")
    write_mbox(root / "Trash", [broken()])
    return root


def write_emls(root: Path) -> Path:
    for name, body in (
        ("2024/Отчёт.eml", first()),
        ("2024/Re Отчёт.eml", second()),
        ("2025/thanks.eml", third()),
        ("notes.txt", b"not mail at all\n"),
    ):
        target = root / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(body)
    return root


def write_emlx(root: Path) -> Path:
    messages_dir = root / "INBOX.mbox" / "Messages"
    messages_dir.mkdir(parents=True)
    for n, body in enumerate((first(), second()), start=1):
        plist = b'<?xml version="1.0"?><plist version="1.0"><dict></dict></plist>\n'
        (messages_dir / f"{n}.emlx").write_bytes(f"{len(body)}       \n".encode() + body + plist)
    return root


PST_FOLDERS = {
    "Personal Folders/Inbox": [first(), second()],
    "Personal Folders/Sent Items": [third()],
}


def write_pst(path: Path) -> Path:
    """Not a real PST: the magic and JSON that the fake readpst understands."""
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {folder: [m.decode("utf-8") for m in items] for folder, items in PST_FOLDERS.items()}
    path.write_bytes(b"!BDN" + json.dumps(payload).encode("utf-8"))
    return path


FAKE_READPST = """\
import json, os, sys
args = sys.argv[1:]
if args == ["-V"]:
    print("ReadPST / LibPST v0.6.76")
    sys.exit(0)
out = args[args.index("-o") + 1]
data = json.loads(open(args[-1], "rb").read()[4:])
for folder, items in data.items():
    os.makedirs(os.path.join(out, folder), exist_ok=True)
    for n, body in enumerate(items, start=1):
        with open(os.path.join(out, folder, f"{n}.eml"), "wb") as fh:
            fh.write(body.encode("utf-8"))
os.makedirs(os.path.join(out, "Personal Folders", "Contacts"), exist_ok=True)
with open(os.path.join(out, "Personal Folders", "Contacts", "1.vcf"), "w") as fh:
    fh.write("BEGIN:VCARD FN:Anna END:VCARD")
print("Processing folders", file=sys.stderr)
sys.exit(int(os.environ.get("FAKE_READPST_EXIT", "0")))
"""


def install_readpst(directory: Path) -> Path:
    """A ``readpst`` on ``PATH`` that turns :func:`write_pst` files into EML folders."""
    directory.mkdir(parents=True, exist_ok=True)
    script = directory / "readpst"
    script.write_text(f"#!{sys.executable}\n{FAKE_READPST}", encoding="utf-8")
    script.chmod(0o755)
    return directory


def path_without_readpst() -> str:
    """``PATH`` with the folders that hold a real readpst removed."""
    keep = []
    for folder in os.environ.get("PATH", "").split(os.pathsep):
        if folder and not (Path(folder) / "readpst").exists():
            keep.append(folder)
    return os.pathsep.join(keep)
