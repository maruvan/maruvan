"""Names of files that a manifest can hold (FR-STO-12, FR-STO-05): every finished package passes
``maruvan verify`` and bagit-python, whatever the files are called at the source."""

from __future__ import annotations

import gzip
import json
import sys
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from email.message import EmailMessage
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, ClassVar
from urllib.parse import quote

import bagit
import pytest
from pydantic import BaseModel

from conftest import DummyStrategy
from folders_fixture import S3, SOURCES, Drive, Nextcloud, Source, Tree, Yandex, paths_of
from mail_fixture import write_mbox
from maruvan_core import package as package_module
from maruvan_core.events import Emitter
from maruvan_core.normalize import normalize_capture
from maruvan_core.package import (
    NAMES_CHECKED,
    RESUME_FILE,
    PackageWriter,
    fits_manifest,
    fitted,
)
from maruvan_core.plugin_api import ResourceCandidate, RunOutput
from maruvan_core.registry import discover_normalizers
from maruvan_core.runner import RunRequest, RunResult, run_project
from maruvan_core.verify import verify_capture
from maruvan_strategies import file_http
from maruvan_strategies.file_http import safe_filename, shown_name
from maruvan_strategies.ftp.listing import parse_list, parse_mlsd
from maruvan_strategies.s3.storage import S3Crawl
from takeout_fixture import PHOTOS, sidecar, write_zip

SPACES = [chr(n) for n in range(sys.maxunicode + 1) if chr(n).isspace()]
BREAKS = [chr(n) for n in range(sys.maxunicode + 1) if len(f"a{chr(n)}b".splitlines()) > 1]
LONG = "z" * 199 + " and the rest"


def make_tree() -> Tree:
    """Names that Maruvan up to 0.4 took over as they are, and those that they turn into."""
    return {
        "a\u2028b.txt": b"line separator",
        "a_b.txt": b"underscore",
        "nel\x85.txt": b"next line",
        "end\u00a0": b"no-break space at the end",
        "\u3000start.txt": b"ideographic space at the start",
        "in the\u3000middle.txt": b"it stays there",
        "dir\u2029x": {"in\u3000": b"in a folder", "plain.txt": b"plain"},
        "dir\u00a0": {"x.txt": b"x"},
        LONG: b"cut right after a space",
    }


SAVED = {
    "nel_.txt": b"next line",
    "end": b"no-break space at the end",
    "start.txt": b"ideographic space at the start",
    "in the\u3000middle.txt": b"it stays there",
    "dir_x/in": b"in a folder",
    "dir_x/plain.txt": b"plain",
    "dir/x.txt": b"x",
    "z" * 199: b"cut right after a space",
}
"""What is saved under one name in every strategy; the first two of the tree share theirs."""


def assert_whole(capture: Path) -> None:
    report = verify_capture(capture)
    assert report.valid, report.problems
    bagit.Bag(str(capture)).validate()


def bagit_valid(capture: Path) -> bool:
    try:
        bagit.Bag(str(capture)).validate()
    except bagit.BagError:
        return False
    return True


def files_of(capture: Path, folder: str = "files") -> dict[str, bytes]:
    root = capture / "data" / folder
    return {p.relative_to(root).as_posix(): p.read_bytes() for p in root.rglob("*") if p.is_file()}


def entities(capture: Path) -> list[dict[str, Any]]:
    path = capture / "data/normalized/entities.jsonl.gz"
    with gzip.open(path, "rt", encoding="utf-8") as fh:
        return [json.loads(line) for line in fh]


def rebuilt(capture: Path) -> str:
    result = normalize_capture(capture, discover_normalizers(), dry_run=True)
    assert result.message is None, result.message
    return result.status


@contextmanager
def up_to_0_4() -> Iterator[None]:
    """Captures are made with the names that Maruvan up to 0.4 gave."""
    with pytest.MonkeyPatch.context() as patch:
        # the code of the functions: modules and default arguments hold the functions themselves
        patch.setattr(safe_filename, "__code__", shown_name.__code__)
        patch.setattr(fitted, "__code__", (lambda path: path).__code__)
        patch.setattr(package_module.PackageWriter, "_check_name", lambda self, path: None)
        patch.setattr(package_module.PackageWriter, "settle_names", lambda self: [])
        yield


needs_spaces = pytest.mark.skipif(
    sys.platform == "win32", reason="Windows takes the space off the end of a name"
)
"""Maruvan up to 0.4 gave such a name to a file."""


# --- names ------------------------------------------------------------------------------


def test_fr_sto_12_no_kind_of_space_or_line_break_is_left() -> None:
    assert {"\x85", "\u2028", "\u2029"} <= set(BREAKS) and "\u3000" in SPACES
    for char in {*SPACES, *BREAKS}:
        for raw in (f"a{char}b", f"{char}a", f"a{char}", f"a.{char}", f"{char}.a", char * 2):
            name = safe_filename(raw)
            assert name and name == name.strip() == name.strip("."), (raw, name)
            assert fits_manifest(f"data/files/{name}"), (raw, name)
            assert safe_filename(name) == name


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("a\u2028b\u2029c\x85d.txt", "a_b_c_d.txt"),
        ("\u00a0\u3000 report.pdf\u2003.\u00a0", "report.pdf"),
        ("no\u00a0break.txt", "no\u00a0break.txt"),  # a space inside a name stays
        ("dir/\u00a0name", "name"),
        ("con\u00a0", "_con"),
        ("\u3000", "download"),
        (LONG, "z" * 199),
        ("z" * 199 + ".and the rest is longer than an extension", "z" * 199),
    ],
)
def test_fr_sto_12_safe_filename(raw: str, expected: str) -> None:
    assert safe_filename(raw) == expected


@pytest.mark.parametrize(
    "raw", ["../../etc/passwd", "CON.txt", 'a<b>c:"d"|e?.pdf', "  .hidden. ", "\ta\n", "я" * 300]
)
def test_fr_sto_12_other_names_are_as_before(raw: str) -> None:
    assert safe_filename(raw) == shown_name(raw)


def test_fitted_names_differ_as_the_old_ones() -> None:
    names = ["a_b", "a\u2028b", "a\u2029b", "a\x85b", "a_b ", "a_b\u00a0", "a_b\u3000"]
    made = [fitted(f"raw/tool/{name}") for name in names]
    assert made[0] == "raw/tool/a_b" and len(set(made)) == len(names)
    assert all(fits_manifest(name) for name in made)
    assert fitted("raw/a\u2028b/c.warc.gz") == fitted("raw/a\u2028b/c.warc.gz")
    assert fitted("raw/a\u2028b/c.warc.gz").endswith("-a_b/c.warc.gz")
    # what the manifest encodes, and a space inside, are no reason to change a name
    assert all(fitted(name) == name for name in ("a\rb\n", "50% off", "a /b", "a\u00a0b"))


@pytest.mark.parametrize("parse", [parse_mlsd, parse_list])
def test_ftp_listing_has_names_with_line_breaks(parse: Callable[[str], Any]) -> None:
    start = "type=file;size=1; " if parse is parse_mlsd else "-rw-r--r-- 1 u g 1 May 01 2024 "
    entries, unparsed = parse(f"{start}a\u2028b.txt\r\n{start}c\x85d\n{start}end\u00a0\r\n")
    assert [entry.name for entry in entries] == ["a\u2028b.txt", "c\x85d", "end\u00a0"]
    assert unparsed == []


# --- the package ------------------------------------------------------------------------


def seal(writer: PackageWriter) -> Path:
    return writer.finalize(
        build_manifest=lambda artifacts: {"capture_id": "cap_test"},
        project_text="",
        readme="",
        bag_info={},
    )


@pytest.mark.parametrize("name", ["a\u2028b.txt", "a\x85", "end\u00a0", "end ", "end\t", "x\x0by"])
def test_fr_sto_05_a_package_refuses_a_name_that_breaks_it(tmp_path: Path, name: str) -> None:
    if sys.platform == "win32" and name in ("end ", "end\t", "x\x0by"):
        pytest.skip("Windows has no such name")
    writer = PackageWriter(tmp_path / "capture")
    with pytest.raises(ValueError, match="manifest of a package cannot hold"):
        writer.path(f"files/{name}")
    with pytest.raises(ValueError, match="manifest of a package cannot hold"):
        writer.register(f"files/{name}", "file")
    # nor is a file taken that was written without asking
    (writer.data / name).write_bytes(b"x")
    with pytest.raises(ValueError, match="manifest of a package cannot hold"):
        seal(writer)
    [(old, new)] = writer.settle_names()
    assert old == name and writer.settle_names() == []
    capture = seal(writer)
    assert (capture / "data" / new).read_bytes() == b"x"
    assert_whole(capture)


def test_fr_sto_05_names_that_a_package_can_hold(tmp_path: Path) -> None:
    writer = PackageWriter(tmp_path / "capture")
    for name in ("a\rb", "a\nb", "end\n", "a\tb", "\u00a0start", "dir\u00a0/x", "a\u3000b"):
        if sys.platform == "win32" and any(char < " " for char in name):
            continue  # it has no such name
        writer.path(f"files/{name}").write_bytes(name.encode())
    assert writer.settle_names() == []
    assert_whole(seal(writer))


def test_settled_names_never_replace_a_file(tmp_path: Path) -> None:
    writer = PackageWriter(tmp_path / "capture")
    writer.path(fitted("raw/a\u2028b")).write_bytes(b"was there")
    (writer.data / "raw/a\u2028b").write_bytes(b"came later")
    [(_, new)] = writer.settle_names()
    assert (writer.data / new).read_bytes() == b"came later"
    assert sorted(files_of(seal(writer), "raw").values()) == [b"came later", b"was there"]


class NamesOfATool(DummyStrategy):
    """Has a file that an external tool named."""

    id: ClassVar[str] = "test.names"
    requires: ClassVar[tuple[str, ...]] = ()
    capabilities: ClassVar[frozenset[Any]] = frozenset()

    async def run(self, ctx: Any, candidate: ResourceCandidate, options: BaseModel) -> RunOutput:
        folder = ctx.require_package().path("raw/tool/.keep").parent
        (folder / "route\u2028.json").write_bytes(b"{}")
        return RunOutput()


def test_fr_sto_05_a_file_that_a_tool_named_is_renamed(tmp_path: Path) -> None:
    project = tmp_path / "names.yaml"
    project.write_text(
        'maruvan: "1.0"\nkind: project\nname: names\ntitle: Names\ndescription: Test.\n'
        "target:\n  url: https://example.org/\nstrategy:\n  id: test.names\n",
        encoding="utf-8",
    )
    events: list[dict[str, Any]] = []
    result = run_project(
        RunRequest(
            path=project,
            storage_root=tmp_path / "storage",
            events=Emitter(events.append),
            strategies={NamesOfATool.id: NamesOfATool},  # type: ignore[dict-item]
        )
    )
    assert result.exit_code == 0 and result.capture_dir, result.message
    assert_whole(result.capture_dir)
    [name] = files_of(result.capture_dir, "raw/tool")
    assert name.endswith("-route_.json")
    [warning] = [e for e in events if name in str(e.get("message"))]
    assert "route\\u2028.json" in warning["message"]
    # the log of the package says how the file was called
    log = (result.capture_dir / "data/logs/maruvan.jsonl").read_text(encoding="utf-8")
    assert name in log


# --- captures ---------------------------------------------------------------------------


@pytest.fixture(params=SOURCES)
def source(
    request: pytest.FixtureRequest, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[Source]:
    source = SOURCES[request.param](tmp_path)
    with source.serve(monkeypatch):
        tree = make_tree()
        if not isinstance(source, Yandex):  # ydiskarc makes one file of these two by itself
            tree["end"] = b"without a space"
        source.set(tree)
        if isinstance(source, Drive):  # a page of Drive has the names without spaces at the ends
            source.use_key(monkeypatch)
        yield source


def test_fr_sto_12_names_of_drive_without_a_key(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = Drive(tmp_path)
    with source.serve(monkeypatch):
        source.set(make_tree())
        assert source.run().exit_code == 0
    saved = files_of(source.capture_dir)
    assert set(SAVED) <= set(saved) and len(saved) == len(make_tree()) + 1
    assert_whole(source.capture_dir)


def test_fr_sto_12_folders_with_every_kind_of_name(source: Source) -> None:
    result = source.run()  # the contract of the tests also runs the normalizer
    assert result.exit_code == 0 and result.capture_dir, result.message
    assert_whole(source.capture_dir)

    contents = {path: body for path, body in paths_of(source.tree).items() if body is not None}
    saved = files_of(source.capture_dir)
    assert sorted(saved.values()) == sorted(contents.values())
    assert {saved["a_b.txt"], saved["a_b-1.txt"]} == {b"line separator", b"underscore"}
    names = {body: name for name, body in saved.items()}
    for name, body in SAVED.items():
        assert names[body] in (name, f"{name}-1")

    # the entity has the name of the source, and the path of the file in the package
    found = {e["title"]: e for e in entities(source.capture_dir) if e["kind"] == "file"}
    assert set(found) == {path.rpartition("/")[2] for path in contents}
    for path, body in contents.items():
        file = found[path.rpartition("/")[2]]["file"]
        assert (source.capture_dir / file["path"]).read_bytes() == body
    folders = {e["title"]: e for e in entities(source.capture_dir) if e["kind"] == "folder"}
    assert {"dir\u2029x", "dir\u00a0"} <= set(folders)
    if isinstance(source, Yandex):  # ydiskarc writes a file into a folder named as at the source
        metadata = folders["dir\u2029x"]["extra"]["ydiskarc_metadata"]
        assert metadata.endswith("-dir_x/_metadata.json")
        assert (source.capture_dir / metadata).is_file()


def test_fr_ver_02_an_incremental_capture_knows_such_files(source: Source) -> None:
    assert source.run().exit_code == 0
    source.mode = "incremental"
    tree = {**source.tree, "new\u2028.txt": b"new"}
    source.set(tree)
    result = source.run()
    assert result.exit_code == 0, result.message
    assert files_of(source.capture_dir) == {"new_.txt": b"new"}
    assert source.events() == {"new": {"new\u2028.txt"}}
    assert_whole(source.capture_dir)


@needs_spaces
def test_fr_sto_06_packages_up_to_0_4_with_such_names(source: Source) -> None:
    with up_to_0_4():
        assert source.run().exit_code == 0
    capture = source.capture_dir
    saved = files_of(capture)
    assert {"a\u2028b.txt", "nel\x85.txt", "end\u00a0", "\u3000start.txt"} <= set(saved)
    # bagit-python ends a line at U+2028; BagIt does not, and the package is as it was made
    assert not bagit_valid(capture)
    report = verify_capture(capture)
    assert report.valid, report.problems
    assert rebuilt(capture) == "same"

    # the next capture has other paths for the same files, and nothing looks changed
    assert source.run().exit_code == 0
    assert source.events() == {}
    assert_whole(source.capture_dir)

    # what is damaged is found: a file under another name, and one that is not there
    (capture / "data/files/end\u00a0").rename(capture / "data/files/other")
    (capture / "data/files/a\u2028b.txt").unlink()
    problems = {(p.kind, p.path) for p in verify_capture(capture).problems}
    assert problems == {
        ("missing", "data/files/end\u00a0"),
        ("extra", "data/files/other"),
        ("missing", "data/files/a\u2028b.txt"),
    }


def test_fr_sto_06_a_space_at_the_end_is_a_part_of_the_name(tmp_path: Path) -> None:
    """Two files whose names differ in a space: one does not stand for the other."""
    writer = PackageWriter(tmp_path / "capture")
    writer._any_names = True
    for name in ("end", "end\u00a0"):
        writer.path(f"files/{name}").write_bytes(b"the same")
    capture = seal(writer)
    assert verify_capture(capture).valid
    (capture / "data/files/end\u00a0").chmod(0o644)  # Windows does not delete a read-only file
    (capture / "data/files/end\u00a0").unlink()
    assert [(p.kind, p.path) for p in verify_capture(capture).problems] == [
        ("missing", "data/files/end\u00a0")
    ]


@pytest.mark.parametrize("older", [False, True])
def test_fr_job_06_resumed_captures(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, older: bool
) -> None:
    """A capture that an earlier version began goes on with the names that it has already."""
    source = S3(tmp_path)
    original = S3Crawl._save
    calls = {"n": 0}

    async def failing(self: Any, item: Any, url: str, captured: Any) -> None:
        calls["n"] += 1
        if calls["n"] == 5:
            self._local_path(item)  # the name is chosen, the file is not there yet
            raise RuntimeError("power cut")
        await original(self, item, url, captured)

    def interrupted() -> None:
        with monkeypatch.context() as patch:
            patch.setattr(S3Crawl, "_save", failing)
            with pytest.raises(RuntimeError, match="power cut"):
                source.run()

    with source.serve(monkeypatch):
        source.set({f"{n}\u2028.txt": str(n).encode() for n in range(8)})
        if older:
            with up_to_0_4():
                interrupted()
        else:
            interrupted()
        [partial] = (source.project_dir / "captures").glob("*.partial")
        state = json.loads((partial / RESUME_FILE).read_text(encoding="utf-8"))
        assert state[NAMES_CHECKED] is True
        if older:
            del state[NAMES_CHECKED]
            (partial / RESUME_FILE).write_text(json.dumps(state), encoding="utf-8")
        result = source.run()
    assert result.exit_code == 0 and result.capture_dir, result.message
    assert result.capture_dir.name == partial.name.removesuffix(".partial")
    assert len(files_of(result.capture_dir)) == 8
    report = verify_capture(result.capture_dir)
    assert report.valid, report.problems
    assert bagit_valid(result.capture_dir) is not older


def test_fr_job_06_a_check_of_yandex_disk_goes_on(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The state of a checked file is one line, whatever its name has."""
    from maruvan_strategies.yandex_disk.storage import YandexDiskCapture

    source = Yandex(tmp_path)
    original = YandexDiskCapture._check_file
    checked: list[str] = []

    def failing(self: Any, listing: Any, entry: Any) -> Any:
        if len(checked) == 2:
            raise RuntimeError("power cut")
        checked.append(entry.path)
        return original(self, listing, entry)

    with source.serve(monkeypatch):
        source.set({"a\u2028b.txt": b"1", "c\x85d.txt": b"2", "e.txt": b"3"})
        with monkeypatch.context() as patch:
            patch.setattr(YandexDiskCapture, "_check_file", failing)
            with pytest.raises(RuntimeError, match="power cut"):
                source.run()
        again: list[str] = []

        def noted(self: Any, listing: Any, entry: Any) -> Any:
            again.append(entry.path)
            return original(self, listing, entry)

        with monkeypatch.context() as patch:
            patch.setattr(YandexDiskCapture, "_check_file", noted)
            assert source.run().exit_code == 0
    assert len(checked) == 2 and not set(again) & set(checked)
    assert_whole(source.capture_dir)


def test_nextcloud_share_of_one_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    source = Nextcloud(tmp_path)
    with source.serve(monkeypatch):
        source.share.root, source.share.name = b"content", "report\u2028.txt"
        for older in (False, True):
            if older:
                with up_to_0_4():
                    result = source.run()
            else:
                result = source.run()
            assert result.exit_code == 0 and result.capture_dir, result.message
            assert rebuilt(result.capture_dir) == "same"
            [file] = [e for e in entities(result.capture_dir) if e["kind"] == "file"]
            assert file["title"] == source.share.name
            if not older:
                assert files_of(result.capture_dir) == {"report_.txt": b"content"}
                assert_whole(result.capture_dir)


class _File(BaseHTTPRequestHandler):
    disposition: ClassVar[str | None] = None

    def log_message(self, format: str, *args: Any) -> None:
        pass

    def do_GET(self) -> None:
        self.send_response(200)
        self.send_header("Content-Type", "text/plain")
        self.send_header("Content-Length", "4")
        if self.disposition is not None:
            self.send_header("Content-Disposition", self.disposition)
        self.end_headers()
        if self.command == "GET":
            self.wfile.write(b"body")

    do_HEAD = do_GET


@pytest.fixture
def origin(monkeypatch: pytest.MonkeyPatch) -> Iterator[str]:
    server = ThreadingHTTPServer(("127.0.0.1", 0), _File)
    threading.Thread(target=server.serve_forever, args=(0.05,), daemon=True).start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}"
    finally:
        server.shutdown()
        server.server_close()


def run_file(directory: Path, url: str) -> RunResult:
    project = directory / "file.yaml"
    project.write_text(
        'maruvan: "1.0"\nkind: project\nname: file\ntitle: File\ndescription: Test.\n'
        f"target:\n  url: {url}\nstrategy:\n  id: file.http\n",
        encoding="utf-8",
    )
    return run_project(RunRequest(path=project, storage_root=directory / "storage"))


@pytest.mark.parametrize("header", [False, True])
def test_file_http_keeps_the_name_as_the_title(
    tmp_path: Path, origin: str, monkeypatch: pytest.MonkeyPatch, header: bool
) -> None:
    # the standard library reads a name in a header without the spaces at its ends
    name = "a\u2028b.txt" if header else "\u00a0a\u2028b.txt\u3000"
    url = f"{origin}/download" if header else f"{origin}/{quote(name)}"
    if header:
        monkeypatch.setattr(_File, "disposition", f"attachment; filename*=UTF-8''{quote(name)}")
    result = run_file(tmp_path, url)
    assert result.exit_code == 0 and result.capture_dir, result.message
    assert files_of(result.capture_dir) == {"a_b.txt": b"body"}
    [entity] = entities(result.capture_dir)
    assert entity["title"] == name and entity["file"]["path"] == "data/files/a_b.txt"
    assert_whole(result.capture_dir)

    with up_to_0_4():
        older = run_file(tmp_path, url)
    assert older.capture_dir and files_of(older.capture_dir) == {name: b"body"}
    assert verify_capture(older.capture_dir).valid and rebuilt(older.capture_dir) == "same"


def test_file_http_a_numbered_name_is_the_title() -> None:
    assert file_http.title_of("a-1.txt", "https://example.org/a.txt", None) == "a-1.txt"


# --- imports ----------------------------------------------------------------------------


def run_import(directory: Path, strategy: str, path: str, options: str) -> Path:
    project = directory / "import.yaml"
    project.write_text(
        'maruvan: "1.1"\nkind: project\nname: import\ntitle: Import\ndescription: Test.\n'
        f"target:\n  path: {path}\nstrategy:\n  id: {strategy}\n  options: {options}\n",
        encoding="utf-8",
    )
    result = run_project(RunRequest(path=project, storage_root=directory / "storage"))
    assert result.exit_code == 0 and result.capture_dir, result.message
    return result.capture_dir


def test_mail_attachments_and_folders(tmp_path: Path) -> None:
    message = EmailMessage()
    message["From"], message["Message-ID"] = "a@example.org", "<1@example.org>"
    message["Subject"] = "Files"
    message.set_content("See the files.")
    names = ["report.pdf", ".report.pdf", LONG]  # the parser of mail makes spaces of line breaks
    for name in names:
        message.add_attachment(name.encode(), maintype="application", subtype="pdf", filename=name)
    write_mbox(tmp_path / "mail" / "In\u2028box\u00a0.mbox", [message.as_bytes()])
    options = "{extract_attachments: true, keep_source: true}"

    capture = run_import(tmp_path, "import.mail", "mail", options)
    assert_whole(capture)
    assert {name.split("/")[0] for name in files_of(capture, "mail")} == {"In_box"}
    given = {e["title"]: e["file"]["path"] for e in entities(capture) if e["kind"] == "file"}
    assert {name: (capture / path).read_bytes() for name, path in given.items()} == {
        name: name.encode() for name in names
    }
    [mail] = [e for e in entities(capture) if e["kind"] == "message"]
    assert mail["extra"]["folder"] == "In\u2028box\u00a0"

    if sys.platform == "win32":
        return  # as in needs_spaces
    with up_to_0_4():
        older = run_import(tmp_path, "import.mail", "mail", options)
    assert {name.split("/")[0] for name in files_of(older, "mail")} == {"In\u2028box\u00a0"}
    assert not bagit_valid(older)
    assert verify_capture(older).valid and rebuilt(older) == "same"


def test_takeout_files(tmp_path: Path) -> None:
    photo = "\u3000photo\u2028.jpg"
    write_zip(
        tmp_path / "takeout.zip",
        {
            f"{PHOTOS}/{photo}": b"photo",
            f"{PHOTOS}/{photo}.json": sidecar(photo, description="Described"),
            "Takeout/Drive/end\u00a0": b"end",
        },
    )
    capture = run_import(tmp_path, "import.google.takeout", "takeout.zip", "{}")
    assert_whole(capture)
    found = {e["title"]: e for e in entities(capture) if e["file"]}
    assert set(found) == {photo, "end\u00a0"}
    assert found["end\u00a0"]["file"]["path"].endswith("/Drive/end")

    with up_to_0_4():
        older = run_import(tmp_path, "import.google.takeout", "takeout.zip", "{}")
    assert verify_capture(older).valid and rebuilt(older) == "same"
