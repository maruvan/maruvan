"""A small local FTP server for ``storage.ftp`` tests.

It serves an in-memory tree and can behave like old or difficult servers: no ``MLSD``,
``LIST`` in DOS form, names in cp1251, no ``REST``, a connection dropped in the middle of
a file, refused anonymous login, or no answer at all.
"""

from __future__ import annotations

import posixpath
import socket
import socketserver
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Literal

MODIFY = "20240501100000"
"""Modification time of every entry, as MLSD and MDTM state it (UTC)."""


@dataclass(frozen=True)
class Link:
    """A symbolic link to another path of the tree."""

    target: str


Tree = dict[str, Any]
"""Folder: name to ``bytes`` (a file), ``dict`` (a folder) or :class:`Link`."""


@dataclass
class FtpConfig:
    tree: Tree
    mlsd: bool = True
    list_format: Literal["unix", "dos"] = "unix"
    encoding: str = "utf-8"
    anonymous: bool = True
    rest: bool = True
    links_as_dirs: bool = False
    """MLSD shows links to folders as ``type=dir`` with the target's ``unique`` fact."""
    drop_once: dict[str, int] = field(default_factory=dict)
    """Path to a byte count: send that many bytes of the file once, then drop the connection."""
    offline: bool = False
    """Close every new connection at once, as a server that went away."""
    fault: tuple[str, Literal["mute", "close"]] | None = None
    """A command that gets no answer (``mute``) or ends the connection (``close``);
    ``CONNECT`` is the greeting of a new connection."""
    denied: set[str] = field(default_factory=set)
    """Paths whose download is refused with 550, as files without read permission."""
    closed: set[str] = field(default_factory=set)
    """Folders that cannot be entered: 550."""
    silent: set[str] = field(default_factory=set)
    """Folders that cannot be read, which the server says only in words, as vsftpd does."""
    odd: dict[str, str] = field(default_factory=dict)
    """Folder to a line of its listing that is like no other."""
    dates: dict[str, datetime] = field(default_factory=dict)
    """Path of a file to the time of its last change."""
    commands: list[str] = field(default_factory=list)
    lock: threading.Lock = field(default_factory=threading.Lock)


class _Server(socketserver.ThreadingTCPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, config: FtpConfig) -> None:
        super().__init__(("127.0.0.1", 0), _Handler)
        self.config = config


class _Handler(socketserver.StreamRequestHandler):
    server: _Server

    def setup(self) -> None:
        super().setup()
        self.config = self.server.config
        self.cwd = "/"
        self.user: str | None = None
        self.rest = 0
        self.passive: socket.socket | None = None

    def handle(self) -> None:
        if self.config.offline or self.fails("CONNECT"):
            return
        self.reply("220 Maruvan test FTP server")
        while True:
            raw = self.rfile.readline()
            if not raw:
                return
            line = raw.decode(self.config.encoding, "surrogateescape").rstrip("\r\n")
            command, _, argument = line.partition(" ")
            command = command.upper()
            with self.config.lock:
                self.config.commands.append(line)
            if self.fails(command):
                return
            handler = getattr(self, f"do_{command}", None)
            if handler is None:
                self.reply("502 Command not implemented")
                continue
            if handler(argument) is False:
                return

    def fails(self, command: str) -> bool:
        """The connection is over after the ``fault``; a mute server waits for the client."""
        fault = self.config.fault
        if fault is None or fault[0] != command:
            return False
        if fault[1] == "mute":
            while self.rfile.readline():
                pass
        return True

    def finish(self) -> None:
        if self.passive is not None:
            self.passive.close()
        super().finish()

    def reply(self, text: str) -> None:
        self.wfile.write((text + "\r\n").encode(self.config.encoding, "surrogateescape"))

    # --- login and session -----------------------------------------------------------

    def do_USER(self, argument: str) -> None:
        self.user = argument
        self.reply("331 Password required")

    def do_PASS(self, argument: str) -> None:
        if self.config.anonymous and self.user == "anonymous":
            self.reply("230 Anonymous login ok")
        else:
            self.reply("530 Login incorrect")

    def do_FEAT(self, argument: str) -> None:
        lines = ["211-Features:", " SIZE", " MDTM", " UTF8"]
        if self.config.mlsd:
            lines.append(" MLST type*;size*;modify*;unique*;")
        if self.config.rest:
            lines.append(" REST STREAM")
        self.reply("\r\n".join([*lines, "211 End"]))

    def do_OPTS(self, argument: str) -> None:
        self.reply("200 OK")

    def do_SYST(self, argument: str) -> None:
        self.reply("215 UNIX Type: L8")

    def do_TYPE(self, argument: str) -> None:
        self.reply("200 Type set")

    def do_NOOP(self, argument: str) -> None:
        self.reply("200 OK")

    def do_PWD(self, argument: str) -> None:
        self.reply(f'257 "{self.cwd}"')

    def do_QUIT(self, argument: str) -> bool:
        self.reply("221 Bye")
        return False

    def do_CWD(self, argument: str) -> None:
        path = self.resolve(argument)
        if isinstance(self.lookup(path), dict) and path not in self.config.closed:
            self.cwd = path
            self.reply("250 OK")
        else:
            self.reply("550 No such folder")

    def do_SIZE(self, argument: str) -> None:
        node = self.lookup(self.resolve(argument))
        if isinstance(node, bytes):
            self.reply(f"213 {len(node)}")
        else:
            self.reply("550 Not a file")

    def do_MDTM(self, argument: str) -> None:
        node = self.lookup(self.resolve(argument))
        self.reply(f"213 {MODIFY}" if isinstance(node, bytes) else "550 Not a file")

    def do_REST(self, argument: str) -> None:
        if not self.config.rest:
            self.reply("502 REST not implemented")
            return
        self.rest = int(argument)
        self.reply(f"350 Restarting at {self.rest}")

    # --- data connection -------------------------------------------------------------

    def do_PASV(self, argument: str) -> None:
        self.open_passive()
        assert self.passive is not None
        port = self.passive.getsockname()[1]
        self.reply(f"227 Entering Passive Mode (127,0,0,1,{port // 256},{port % 256})")

    def do_EPSV(self, argument: str) -> None:
        self.open_passive()
        assert self.passive is not None
        self.reply(f"229 Entering Extended Passive Mode (|||{self.passive.getsockname()[1]}|)")

    def open_passive(self) -> None:
        if self.passive is not None:
            self.passive.close()
        self.passive = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.passive.bind(("127.0.0.1", 0))
        self.passive.listen(1)
        self.passive.settimeout(5)

    def data_connection(self) -> socket.socket:
        assert self.passive is not None, "PASV first"
        conn, _ = self.passive.accept()
        self.passive.close()
        self.passive = None
        return conn

    def do_MLSD(self, argument: str) -> None:
        if not self.config.mlsd:
            self.reply("500 Unknown command")
            return
        self.send_listing(argument, self.mlsd_lines)

    def do_LIST(self, argument: str) -> None:
        self.send_listing(argument, self.list_lines)

    def send_listing(self, argument: str, lines: Any) -> None:
        path = self.resolve(argument) if argument and not argument.startswith("-") else self.cwd
        folder = self.lookup(path)
        if not isinstance(folder, dict):
            self.reply("550 No such folder")
            return
        self.reply("150 Here comes the listing")
        conn = self.data_connection()
        if path in self.config.silent:
            conn.close()
            self.reply("226 Transfer done (but failed to open directory).")
            return
        found = [*lines(path, folder), *filter(None, [self.config.odd.get(path)])]
        text = "".join(line + "\r\n" for line in found)
        conn.sendall(text.encode(self.config.encoding, "surrogateescape"))
        conn.close()
        self.reply("226 Listing sent")

    def do_RETR(self, argument: str) -> bool:
        path = self.resolve(argument)
        node = self.lookup(path)
        rest, self.rest = self.rest, 0
        if not isinstance(node, bytes):
            self.reply("550 No such file")
            return True
        if path in self.config.denied:
            self.reply("550 Permission denied")
            return True
        self.reply(f"150 Opening data connection for {posixpath.basename(path)}")
        conn = self.data_connection()
        with self.config.lock:
            drop = self.config.drop_once.pop(path, None)
        if drop is not None:
            conn.sendall(node[rest : rest + drop])
            conn.close()
            return False  # the control connection goes down too
        conn.sendall(node[rest:])
        conn.close()
        self.reply("226 Transfer complete")
        return True

    # --- tree ------------------------------------------------------------------------

    def resolve(self, argument: str) -> str:
        path = posixpath.normpath(posixpath.join(self.cwd, argument or "."))
        return "/" if path in (".", "//") else path

    def lookup(self, path: str, follow: bool = True) -> Any:
        node: Any = self.config.tree
        for part in [p for p in path.split("/") if p]:
            if not isinstance(node, dict) or part not in node:
                return None
            node = node[part]
            if isinstance(node, Link) and follow:
                node = self.lookup(node.target)
        return node

    def mlsd_lines(self, path: str, folder: Tree) -> Iterator[str]:
        yield f"type=cdir;modify={MODIFY};unique={id(folder):x}; ."
        for name, node in folder.items():
            date = self.config.dates.get(posixpath.join(path, name))
            if isinstance(node, Link):
                target = self.lookup(node.target)
                if self.config.links_as_dirs and isinstance(target, dict):
                    yield f"type=dir;modify={MODIFY};unique={id(target):x}; {name}"
                else:
                    yield f"type=OS.unix=slink:{node.target};modify={MODIFY}; {name}"
            elif isinstance(node, dict):
                yield f"type=dir;modify={MODIFY};unique={id(node):x};UNIX.mode=0755; {name}"
            else:
                modify = f"{date:%Y%m%d%H%M%S}" if date else MODIFY
                yield f"type=file;size={len(node)};modify={modify};UNIX.mode=0644; {name}"

    def list_lines(self, path: str, folder: Tree) -> Iterator[str]:
        if self.config.list_format == "dos":
            for name, node in folder.items():
                if isinstance(node, dict):
                    yield f"05-01-24  10:00AM       <DIR>          {name}"
                elif isinstance(node, bytes):
                    yield f"05-01-24  10:00AM {len(node):>20} {name}"
            return
        yield f"total {len(folder)}"
        for name, node in folder.items():
            if isinstance(node, Link):
                link = f"{name} -> {node.target}"
                yield f"lrwxrwxrwx   1 ftp      ftp            10 May  1 10:00 {link}"
            elif isinstance(node, dict):
                yield f"drwxr-xr-x   2 ftp      ftp          4096 May  1  2024 {name}"
            else:
                date = self.config.dates.get(posixpath.join(path, name))
                when = f"{date:%b} {date.day:>2} {date:%H:%M}" if date else "May  1 10:00"
                yield f"-rw-r--r--   1 ftp      ftp      {len(node):>8} {when} {name}"


@contextmanager
def serve_ftp(config: FtpConfig) -> Iterator[str]:
    """Run the server in a thread; yields its ``ftp://127.0.0.1:PORT`` address."""
    server = _Server(config)
    thread = threading.Thread(target=server.serve_forever, args=(0.02,), daemon=True)
    thread.start()
    try:
        yield f"ftp://127.0.0.1:{server.server_address[1]}"
    finally:
        server.shutdown()
        server.server_close()
