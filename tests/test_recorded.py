"""Contents that a package keeps only in WARC records (FR-SRCH-02, FR-VIEW-31, ADR-0047). The
contract of a capture reads every such file of the other tests; here is what goes wrong."""

from __future__ import annotations

import gzip
import hashlib
import io
from pathlib import Path
from typing import Any

import pytest
from warcio.archiveiterator import ArchiveIterator

from maruvan_core import recorded
from maruvan_core.errors import MaruvanError
from maruvan_core.recorded import Contents, NotKept, Place, ReadingStopped, is_there, place_of
from maruvan_core.warc import WarcRecorder

BODIES = {"a": b"the first content", "b": b"the second content " * 5000, "c": b""}


class Package:
    """A package of one WARC file with a record for each of the bodies."""

    def __init__(self, root: Path) -> None:
        self.root = root.resolve()
        self.recorder = WarcRecorder(self.root / "data/api", "t", {})
        self.ids: dict[str, str] = {}
        self.sums: dict[str, str] = {}

    def response(
        self, name: str, body: bytes, status: int = 200, headers: Any = (), url: str = ""
    ) -> None:
        ids = self.recorder.write_exchange(
            method="GET",
            url=url or f"https://example.org/{name}",
            request_headers=[],
            status=status,
            reason="R",
            http_version="HTTP/1.1",
            response_headers=list(headers),
            payload=io.BytesIO(body),
            payload_length=len(body),
        )
        self.ids[name], self.sums[name] = ids["response"], hashlib.sha256(body).hexdigest()

    @property
    def warc(self) -> Path:
        return self.recorder.files[0]

    def place(self, name: str, **changes: Any) -> Place:
        path = f"data/api/{self.warc.name}"
        found = {"path": path, "record": self.ids[name].strip("<>"), "sha256": self.sums[name]}
        return Place(**{**found, **changes})

    def offsets(self) -> dict[str, int]:
        with self.warc.open("rb") as stream:
            records = ArchiveIterator(stream)
            return {
                str(record.rec_headers.get_header("WARC-Record-ID")): records.get_record_offset()
                for record in records
            }


@pytest.fixture
def package(tmp_path: Path) -> Package:
    package = Package(tmp_path / "capture")
    for name, body in BODIES.items():
        package.response(name, body)
    package.recorder.close()
    return package


def test_a_record_is_found_by_its_id_and_by_its_offset(package: Package) -> None:
    offsets = package.offsets()
    with Contents() as contents:
        for name in ("b", "a", "c", "b"):  # not in the order of the file, and again
            assert contents.file(package.root, package.place(name)).read_bytes() == BODIES[name]
            at = package.place(name, record=f"offset:{offsets[package.ids[name]]}")
            assert contents.file(package.root, at).read_bytes() == BODIES[name]
            with contents.open(package.root, package.place(name)) as stream:
                assert stream.read(9) == BODIES[name][:9]


def test_a_warc_file_is_read_only_as_far_as_the_record_is(
    package: Package, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[str] = []
    monkeypatch.setattr(
        recorded, "_has_content", lambda record: seen.append(record.rec_type) or True
    )
    with Contents() as contents:
        contents.file(package.root, package.place("a"))
        first = len(seen)
        contents.file(package.root, package.place("b"))
        contents.file(package.root, package.place("a"))
        assert first < len(seen) < len(package.offsets())
        contents.file(package.root, package.place("c"))
        with pytest.raises(NotKept):
            contents.file(package.root, package.place("a", record="urn:uuid:none"))
        everything = len(seen)
        assert everything == len(package.offsets())
        with pytest.raises(NotKept):
            contents.file(package.root, package.place("a", record="urn:uuid:none"))
        assert len(seen) == everything


def test_a_warc_file_that_is_not_compressed(package: Package) -> None:
    plain = package.warc.with_suffix("")
    plain.write_bytes(gzip.decompress(package.warc.read_bytes()))
    with Contents() as contents:
        for name in ("a", "c", "b"):
            place = package.place(name, path=f"data/api/{plain.name}")
            assert contents.file(package.root, place).read_bytes() == BODIES[name]


def test_the_last_answer_of_an_address_counts(tmp_path: Path) -> None:
    """The files of a wiki are known by their addresses. A capture that was interrupted asks
    again, and a refusal is no content."""
    package = Package(tmp_path / "capture")
    url = "https://example.org/file?token=secret"
    package.response("early", b"early", url=url)
    package.response("late", b"late", url=url)
    package.response("refused", b"no", status=503, url=url)
    package.recorder.close()
    entity = {
        "kind": "file",
        "url": "https://example.org/file?token=<masked>",
        "file": None,
        "content_hash": f"sha256:{package.sums['late']}",
        "raw_ref": {"artifact": "data/wiki/files.jsonl", "locator": "line:1"},
        "extra": {"payload_policy": "warc-only"},
    }
    place = place_of(entity)
    assert place is not None and is_there(package.root, place)
    with Contents() as contents:
        assert contents.file(package.root, place).read_bytes() == b"late"
        with pytest.raises(NotKept):
            contents.file(package.root, Place(place.path, "url:https://example.org/no", ""))
    assert place_of({**entity, "extra": {}}) is None


@pytest.mark.parametrize("encoding", ["gzip", "deflate"])
def test_a_compressed_answer_is_unpacked(tmp_path: Path, encoding: str) -> None:
    import zlib

    package = Package(tmp_path / "capture")
    text = b"Rules of the harbour " * 1000
    data = gzip.compress(text) if encoding == "gzip" else zlib.compress(text)
    package.response("rules", data, headers=[("Content-Encoding", encoding)])
    package.recorder.close()
    with Contents() as contents:
        # the SHA-256 is of what came
        assert contents.file(package.root, package.place("rules")).read_bytes() == text
        with pytest.raises(MaruvanError, match="too large"):
            contents.file(package.root, package.place("rules", sha256="f" * 64), 1000)


def test_what_is_not_the_saved_content_is_not_given(package: Package) -> None:
    place = package.place("a", sha256="f" * 64)
    offset = package.offsets()[package.ids["b"]]
    with Contents() as contents:
        with pytest.raises(MaruvanError, match="not the content that was saved"):
            contents.file(package.root, place)
        with pytest.raises(MaruvanError):
            contents.file(package.root, package.place("a", record=f"offset:{offset + 3}"))
        with pytest.raises(MaruvanError):
            contents.file(package.root, package.place("a", record="offset:99999999"))
        for path in ("data/api/none.warc.gz", "../other.warc.gz", "/etc/passwd.warc"):
            with pytest.raises(NotKept):
                contents.file(package.root, package.place("a", path=path))
        # one failure does not spoil the rest
        assert contents.file(package.root, package.place("a")).read_bytes() == BODIES["a"]


def test_a_damaged_warc_file_gives_what_is_before_the_damage(package: Package) -> None:
    data = bytearray(package.warc.read_bytes())
    at = package.offsets()[package.ids["b"]]
    data[at + 40 : at + 80] = b"\xff" * 40
    package.warc.write_bytes(data)
    with Contents() as contents:
        assert contents.file(package.root, package.place("a")).read_bytes() == BODIES["a"]
        with pytest.raises(MaruvanError):
            contents.file(package.root, package.place("b"))


def test_copies_do_not_pile_up(package: Package, monkeypatch: pytest.MonkeyPatch) -> None:
    with Contents(keep=2) as contents:
        copies = [contents.file(package.root, package.place(name)) for name in "abc"]
        assert [copy.exists() for copy in copies] == [False, True, True]
        assert contents.file(package.root, package.place("c")) == copies[2]
        monkeypatch.setattr(recorded, "KEPT_BYTES", 10)
        last = contents.file(package.root, package.place("b"))
        assert last.exists() and not copies[2].exists()
    assert not last.parent.exists()


def test_the_work_can_be_stopped(package: Package) -> None:
    stop = False
    with Contents(stop=lambda: stop) as contents:
        contents.file(package.root, package.place("a"))
        stop = True
        with pytest.raises(ReadingStopped):
            contents.file(package.root, package.place("b"))
        stop = False
        assert contents.file(package.root, package.place("b")).read_bytes() == BODIES["b"]


@pytest.mark.parametrize(
    "changes",
    [
        {"kind": "media"},  # the hash of a message that names it
        {"content_hash": None},
        {"content_hash": "sha256:short"},
        {"extra": {"not_saved": "skipped:max_file_size"}},
        {"extra": {"state": "failed"}},
        {"raw_ref": None},
        {"raw_ref": {"artifact": "data/web/a.warc.gz", "locator": None}},
        {"raw_ref": {"artifact": "data/raw/list.jsonl", "locator": "line:3"}},
    ],
)
def test_an_entity_without_a_content(changes: dict[str, Any]) -> None:
    entity = {
        "kind": "file",
        "file": None,
        "content_hash": f"sha256:{'a' * 64}",
        "raw_ref": {"artifact": "data/web/a.warc.gz", "locator": "<urn:uuid:1>"},
        "extra": {"state": "saved"},
    }
    assert place_of(entity) == Place("data/web/a.warc.gz", "urn:uuid:1", "a" * 64)
    assert place_of({**entity, **changes}) is None
