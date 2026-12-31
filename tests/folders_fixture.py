"""Sources with folders that the tests change between two captures, one for each strategy that
lists folders: the same tree on a local FTP, S3, Nextcloud, Yandex Disk and Google Drive.

A path names an item in the tests: ``docs/`` is a folder, ``docs/a.txt`` a file, and an empty
path is the folder of the link. The history knows only the ``native_id`` of each strategy.
"""

from __future__ import annotations

import hashlib
import json
import os
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Literal
from urllib.parse import quote

import pytest

from ftp_server import FtpConfig, serve_ftp
from gdrive_server import API_KEY, DriveConfig, Node, drive_endpoints, serve_drive
from maruvan_core.checked import CHECKED, read_checked
from maruvan_core.credentials import CredentialStore
from maruvan_core.events import Emitter, Sink
from maruvan_core.history import open_history
from maruvan_core.runner import RunRequest, RunResult, run_project
from maruvan_core.storage import Storage
from maruvan_strategies.gdrive import links
from maruvan_strategies.yandex_disk.api import PublicApi
from nextcloud_server import NextcloudConfig, ShareConfig, file_id, serve_nextcloud
from s3_server import S3Config, S3Object, serve_s3
from tool_fixture import path_without
from yandex_disk_server import (
    PublicResource,
    YandexConfig,
    _resource_id,
    install_ydiskarc,
    serve_yandex,
)

Tree = dict[str, Any]
LINK = "https://disk.yandex.ru/d/Folder0001"
HOUR = timedelta(hours=1)
Mode = Literal["full", "incremental"]


def paths_of(tree: Tree, above: str = "") -> dict[str, bytes | None]:
    """Everything in a tree: the content of the files, ``None`` for a folder."""
    found: dict[str, bytes | None] = {"": None} if not above else {}
    for name, node in tree.items():
        if isinstance(node, dict):
            found |= {f"{above}{name}/": None, **paths_of(node, f"{above}{name}/")}
        else:
            found[above + name] = node
    return found


class Source:
    """One server and one project that saves it. ``denied`` are files that it does not give."""

    strategy: str
    network = "  per_host_rps: 500\n"

    def __init__(self, directory: Path) -> None:
        self.storage = directory / "storage"
        self.file = directory / "project.yaml"
        self.url = ""
        self.names: dict[tuple[str, str], str] = {}
        """The path of every item there ever was, by its kind and ``native_id``."""
        self.denied: set[str] = set()
        self.tree: Tree = {}
        self.turn = -1
        self.options: dict[str, Any] = {}
        self.credentials: list[str] = []
        self.capture_dir = directory
        self.dates: dict[str, datetime] = {}
        """When each file was changed: every content that is put there has a time of its own."""
        self.mode: Mode | None = None
        self.sink: Sink | None = None
        self.fresh = False

    @contextmanager
    def serve(self, monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
        raise NotImplementedError

    def set(self, tree: Tree) -> None:
        before, now = paths_of(self.tree), paths_of(tree)
        self.tree = tree
        self.turn += 1
        for path, content in now.items():
            kind = "file" if path and not path.endswith("/") else "folder"
            self.names[kind, self.native_id(path)] = path
            if content is not None and before.get(path) != content:
                self.dates[path] = datetime(2024, 5, 1, 10, tzinfo=UTC) + self.turn * HOUR
        self.show()

    def show(self) -> None:
        raise NotImplementedError

    def native_id(self, path: str) -> str:
        raise NotImplementedError

    def there_now(self) -> set[str]:
        return set(paths_of(self.tree))

    # --- captures ----------------------------------------------------------------------

    def run(self, **options: Any) -> RunResult:
        """A capture; the options are added to those that the source always has."""
        chosen = {**self.options, **options}
        self.file.write_text(
            'maruvan: "1.0"\nkind: project\nname: folders\ntitle: Folders\ndescription: Test.\n'
            f"target:\n  url: {self.url}\nnetwork:\n{self.network}"
            + (f"credentials: {json.dumps(self.credentials)}\n" if self.credentials else "")
            + f"strategy:\n  id: {self.strategy}\n  options: {json.dumps(chosen)}\n",
            encoding="utf-8",
        )
        result = run_project(
            RunRequest(
                path=self.file,
                storage_root=self.storage,
                events=Emitter(self.sink),
                http_backoff=0.0,
                mode=self.mode,
                fresh=self.fresh,
            )
        )
        if result.capture_dir is not None:
            self.capture_dir = result.capture_dir
        return result

    @property
    def project_dir(self) -> Path:
        return Storage(self.storage).project_dir("default", "folders")

    @property
    def manifest(self) -> dict[str, Any]:
        """Of the last capture."""
        found: dict[str, Any] = json.loads(
            (self.capture_dir / "maruvan.json").read_text(encoding="utf-8")
        )
        return found

    @property
    def capture_id(self) -> str:
        return str(self.manifest["capture_id"])

    @property
    def areas(self) -> Any:
        """What the last capture says it listed."""
        return self.manifest["coverage"].get("checked")

    @property
    def unread(self) -> set[str]:
        """The branches that the last capture did not read, by path."""
        [area] = self.areas
        assert area["of"] == self.native_id("") and area["by"] == "listing"
        return {
            next((path for (_, one), path in self.names.items() if one == native), native)
            for native in area.get("except", ())
        }

    @property
    def lines(self) -> dict[str, str]:
        """What the last capture named and did not save: path and state."""
        path = self.capture_dir / "data" / CHECKED
        if not path.exists():
            return {}
        return {
            self.names.get((line.kind, line.native_id), line.native_id): line.state
            for line in read_checked(path)
        }

    def events(self) -> dict[str, set[str]]:
        """What the history says of the last capture: paths by event."""
        with open_history(self.storage, self.project_dir)[0] as history:
            found: dict[str, set[str]] = {}
            for row in history.changed(self.capture_id, limit=1000):
                name = self.names.get((row["kind"], row["native_id"]), row["native_id"])
                found.setdefault(row["event"], set()).add(name)
        return found

    def there(self) -> set[str]:
        """What the source has now, as the history knows it."""
        with open_history(self.storage, self.project_dir)[0] as history:
            return {
                self.names.get((kind, native_id), native_id)
                for kind, native_id, state in history.at(self.capture_id)
                if state == "there"
            }


class Ftp(Source):
    strategy = "storage.ftp"

    @contextmanager
    def serve(self, monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
        self.config = FtpConfig({"pub": {}})
        with serve_ftp(self.config) as url:
            self.url = f"{url}/pub/"
            yield

    def show(self) -> None:
        self.config.tree["pub"] = self.tree
        self.config.denied = {f"/pub/{path}" for path in self.denied}
        self.config.dates = {f"/pub/{path}": date for path, date in self.dates.items()}

    def native_id(self, path: str) -> str:
        return self.url + quote(path)


class S3(Source):
    strategy = "storage.s3.public"

    @contextmanager
    def serve(self, monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
        self.config = S3Config({"public": {}})
        with serve_s3(self.config) as url:
            self.url = f"{url}/public/"
            yield

    def there_now(self) -> set[str]:
        """A folder of a bucket is there as long as a key begins with it."""
        files = [path for path, content in paths_of(self.tree).items() if content is not None]
        found = {""} | set(files)
        for path in files:
            parts = path.split("/")[:-1]
            found |= {"/".join(parts[: n + 1]) + "/" for n in range(len(parts))}
        return found

    def show(self) -> None:
        found = paths_of(self.tree).items()
        self.config.buckets["public"] = {
            path: S3Object(content, modified=f"{self.dates[path]:%Y-%m-%dT%H:%M:%S.000Z}")
            for path, content in found
            if content is not None
        }
        self.config.denied = set(self.denied)

    def native_id(self, path: str) -> str:
        return self.url + quote(path)


class Nextcloud(Source):
    strategy = "cloud.nextcloud.public"

    @contextmanager
    def serve(self, monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
        self.share = ShareConfig({})
        with serve_nextcloud(NextcloudConfig({"Share0001": self.share})) as url:
            self.origin = url
            self.url = f"{url}/s/Share0001"
            yield

    def show(self) -> None:
        self.share.root = self.tree
        self.share.denied = {f"/{path}" for path in self.denied}
        self.share.dates = {f"/{path}": date for path, date in self.dates.items()}

    def native_id(self, path: str) -> str:
        return f"{self.origin}#fileid={file_id('/' + path.rstrip('/'))}"


class Yandex(Source):
    strategy = "cloud.yandex_disk.public"

    @contextmanager
    def serve(self, monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
        if sys.platform == "win32":
            pytest.skip("the fake ydiskarc is a script")
        tools = self.storage.parent / "tools"
        install_ydiskarc(tools / "bin")
        monkeypatch.setenv("PATH", f"{tools / 'bin'}{os.pathsep}{path_without('ydiskarc')}")
        monkeypatch.setenv("MARUVAN_TOOLS_DIR", str(tools / "managed"))
        self.resource = PublicResource({})
        self.url = LINK
        with serve_yandex(YandexConfig({LINK: self.resource})) as api:
            monkeypatch.setattr(PublicApi, "base", api)
            monkeypatch.setenv("FAKE_YDISKARC_API", api)
            yield

    def show(self) -> None:
        self.resource.root = self.tree
        self.resource.broken_downloads = {f"/{path}" for path in self.denied}
        self.resource.dates = {f"/{path}": date for path, date in self.dates.items()}

    def native_id(self, path: str) -> str:
        return f"{LINK}#resource_id={_resource_id(LINK, '/' + path.rstrip('/'))}"


class Drive(Source):
    strategy = "cloud.gdrive.public"

    @contextmanager
    def serve(self, monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
        self.url = f"https://drive.google.com/drive/folders/{self.native_id('')}"
        self.config = DriveConfig(Node(self.native_id(""), "Shared", "folder"))
        with serve_drive(self.config) as url:
            monkeypatch.setattr(links, "ENDPOINTS", drive_endpoints(url))
            yield

    def use_key(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """Drive API instead of the pages of the web."""
        monkeypatch.setenv("MARUVAN_CRED_GOOGLE", API_KEY)
        credentials = self.storage.parent / "credentials"
        monkeypatch.setenv("MARUVAN_CREDENTIALS_DIR", str(credentials))
        CredentialStore().bind_secret("api_key", "google", ["127.0.0.1"])
        self.network += "credentials:\n  - api_key:google\n"

    def _node(self, path: str, content: Any) -> Node:
        """A file, a folder, or what a test put into the tree as a node of its own."""
        node_id, name = self.native_id(path), path.rstrip("/").rpartition("/")[2] or "Shared"
        if isinstance(content, Node):
            return content
        if isinstance(content, dict):
            inside = [
                self._node(f"{path}{one}{'/' if isinstance(node, dict) else ''}", node)
                for one, node in content.items()
            ]
            return Node(node_id, name, "folder", children=inside)
        modified = f"{self.dates[path]:%Y-%m-%dT%H:%M:%S.000Z}"
        return Node(
            *(node_id, name),
            body=content,
            no_download=path in self.denied,
            modified=modified,
        )

    def show(self) -> None:
        self.config.root = self._node("", self.tree)
        self.config.index()

    def native_id(self, path: str) -> str:
        return "1" + hashlib.sha256(path.encode()).hexdigest()[:32]


SOURCES: dict[str, type[Source]] = {
    "ftp": Ftp,
    "s3": S3,
    "nextcloud": Nextcloud,
    "yandex": Yandex,
    "gdrive": Drive,
}
