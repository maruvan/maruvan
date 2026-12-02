"""A minimal FTP server for tests: anonymous login, passive mode, MLSD, LIST, RETR."""

from __future__ import annotations

import socket
import socketserver
import threading
from collections.abc import Iterator
from contextlib import contextmanager

FILES: dict[str, bytes] = {
    "/pub/readme.txt": b"hello ftp\n",
    "/pub/data/report.csv": b"a,b\n1,2\n",
    "/pub/Отчёт.txt": "привет\n".encode(),
    "/listonly/old.txt": b"listed by LIST\n",
    "/listonly/sub/deep.txt": b"deep\n",
    "/other/x.txt": b"outside the prefix\n",
}
NO_MLSD = ("/listonly",)  # directories where the server answers MLSD with 500


def _children(directory: str) -> dict[str, bool]:
    prefix = directory.rstrip("/") + "/"
    found: dict[str, bool] = {}
    for path in FILES:
        if path.startswith(prefix):
            rest = path[len(prefix) :]
            name, _, more = rest.partition("/")
            found[name] = found.get(name, False) or bool(more)
    return found


def _is_dir(path: str) -> bool:
    return path in ("", "/") or bool(_children(path))


class Handler(socketserver.StreamRequestHandler):
    def reply(self, line: str) -> None:
        self.wfile.write((line + "\r\n").encode("utf-8"))

    def handle(self) -> None:
        self.cwd = "/"
        self.passive: socket.socket | None = None
        self.reply("220 test server")
        while True:
            raw = self.rfile.readline()
            if not raw:
                return
            line = raw.decode("utf-8", errors="replace").strip()
            command, _, argument = line.partition(" ")
            command = command.upper()
            if command == "QUIT":
                self.reply("221 bye")
                return
            handler = getattr(self, f"do_{command}", None)
            if handler is None:
                self.reply("502 not implemented")
            else:
                handler(argument)

    def path(self, argument: str) -> str:
        path = argument if argument.startswith("/") else self.cwd.rstrip("/") + "/" + argument
        return path.rstrip("/") or "/"

    def do_USER(self, argument: str) -> None:
        self.reply("331 send password")

    def do_PASS(self, argument: str) -> None:
        self.reply("230 logged in")

    def do_TYPE(self, argument: str) -> None:
        self.reply("200 type set")

    def do_PWD(self, argument: str) -> None:
        self.reply(f'257 "{self.cwd}"')

    def do_CWD(self, argument: str) -> None:
        path = self.path(argument)
        if _is_dir(path):
            self.cwd = path
            self.reply("250 ok")
        else:
            self.reply("550 not a directory")

    def do_PASV(self, argument: str) -> None:
        self.passive = socket.socket()
        self.passive.bind(("127.0.0.1", 0))
        self.passive.listen(1)
        port = self.passive.getsockname()[1]
        self.reply(f"227 Entering Passive Mode (127,0,0,1,{port // 256},{port % 256})")

    def send_data(self, data: bytes) -> None:
        assert self.passive is not None
        self.reply("150 opening data connection")
        conn, _ = self.passive.accept()
        try:
            conn.sendall(data)
        finally:
            conn.close()
            self.passive.close()
            self.passive = None
        self.reply("226 transfer complete")

    def do_MLSD(self, argument: str) -> None:
        if any(self.cwd.startswith(p) for p in NO_MLSD):
            self.reply("500 MLSD not understood")
            return
        lines = [
            f"type={'dir' if is_dir else 'file'}; {name}"
            for name, is_dir in _children(self.cwd).items()
        ]
        self.send_data(("type=cdir; .\r\n" + "".join(f"{entry}\r\n" for entry in lines)).encode())

    def do_LIST(self, argument: str) -> None:
        lines = [
            f"{'drwxr-xr-x' if is_dir else '-rw-r--r--'} 1 ftp ftp 10 Jan 01 2020 {name}"
            for name, is_dir in _children(self.cwd).items()
        ]
        self.send_data("".join(f"{entry}\r\n" for entry in lines).encode())

    def do_RETR(self, argument: str) -> None:
        path = self.path(argument)
        if path not in FILES:
            self.reply("550 no such file")
            return
        self.send_data(FILES[path])


@contextmanager
def serve_ftp() -> Iterator[str]:
    server = socketserver.ThreadingTCPServer(("127.0.0.1", 0), Handler)
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield f"ftp://127.0.0.1:{server.server_address[1]}"
    finally:
        server.shutdown()
        server.server_close()
