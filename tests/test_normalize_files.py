"""Files and folders rebuilt from the WARC records of a capture (FR-ENT-07, ADR-0036).

The tests of each strategy check its normalizer too, through ``capture_contract.py``. Here
are the captures whose records alone do not tell everything: names that collide, records
written twice, redirects, and records that are damaged.
"""

from __future__ import annotations

import json
import shutil
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from capture_contract import check_normalizer
from ftp_server import FtpConfig, serve_ftp
from maruvan_core.export import iter_entities
from maruvan_core.normalize import CaptureReader, NormalizeResult, normalize_capture
from maruvan_core.registry import discover_normalizers
from maruvan_core.runner import RunRequest, RunResult, run_project
from maruvan_core.warc import WarcRecorder
from maruvan_core.warcindex import WarcIndex
from maruvan_strategies.ftp.storage import FtpState
from maruvan_strategies.nextcloud.storage import NextcloudState
from maruvan_strategies.s3.storage import S3State
from maruvan_strategies.saved_files import numbered_names
from nextcloud_server import NextcloudConfig, ShareConfig, serve_nextcloud
from s3_server import S3Config, S3Object, serve_s3

TOKEN = "AbCdEf123456"
COLLIDING = {
    # one name on every platform (FR-STO-12), and the same content in two of them
    "q/a?.txt": b"one",
    "q/a*.txt": b"two",
    "q/a_.txt": b"one",
    # one name on the disks of macOS and Windows
    "q/README": b"upper",
    "q/readme": b"lower",
}
POLICIES = ("both", "files-only", "warc-only")


def run(tmp_path: Path, strategy: str, url: str, **options: Any) -> RunResult:
    project = tmp_path / "p.yaml"
    document = {
        "maruvan": "1.0",
        "kind": "project",
        "name": "p",
        "title": "P",
        "description": "Test.",
        "target": {"url": url},
        "network": {"per_host_rps": 1000, "host_overrides": {"old.example.test": "127.0.0.1"}},
        "strategy": {"id": strategy, "options": options},
    }
    project.write_text(json.dumps(document), encoding="utf-8")
    return run_project(RunRequest(path=project, storage_root=tmp_path / "storage"))


def saved(result: RunResult) -> Path:
    assert result.exit_code == 0, result.message
    assert result.capture_dir is not None
    return result.capture_dir


def rebuild(capture: Path) -> NormalizeResult:
    return normalize_capture(capture, discover_normalizers(), dry_run=True)


def tree(files: dict[str, bytes]) -> dict[str, Any]:
    folders: dict[str, Any] = {}
    for path, body in files.items():
        folder, _, name = path.partition("/")
        folders.setdefault(folder, {})[name] = body
    return folders


# --- names --------------------------------------------------------------------------------


def test_fr_sto_12_numbered_names() -> None:
    def three(path: str) -> list[str]:
        names = numbered_names(path)
        return [next(names) for _ in range(3)]

    assert three("files/a.txt") == ["files/a.txt", "files/a-1.txt", "files/a-2.txt"]
    assert three("files/v1.0/README") == [f"files/v1.0/README{end}" for end in ("", "-1", "-2")]


@pytest.mark.parametrize("policy", POLICIES)
def test_fr_ent_07_files_whose_names_collide(tmp_path: Path, policy: str) -> None:
    """Records do not say under which name a body went to ``files/``."""
    objects = {key: S3Object(body) for key, body in COLLIDING.items()}
    share = ShareConfig(tree({k: v for k, v in COLLIDING.items() if "?" not in k}))
    with (
        serve_s3(S3Config({"public": objects})) as s3,
        serve_ftp(FtpConfig(tree(COLLIDING))) as ftp,
        serve_nextcloud(NextcloudConfig({TOKEN: share})) as nextcloud,
    ):
        for n, (strategy, url, count) in enumerate(
            (
                ("storage.s3.public", f"{s3}/public/", 5),
                ("storage.ftp", f"{ftp}/", 5),
                ("cloud.nextcloud.public", f"{nextcloud}/s/{TOKEN}", 4),
            )
        ):
            folder = tmp_path / str(n)
            folder.mkdir()
            capture = saved(run(folder, strategy, url, payload_policy=policy))
            check_normalizer(capture, strategy)
            files = [e for e in iter_entities(capture) if e["kind"] == "file"]
            assert len(files) == count, strategy
            paths = {e["file"]["path"] for e in files if e["file"]}
            assert len(paths) == (0 if policy == "warc-only" else count), strategy


# --- records ------------------------------------------------------------------------------


@pytest.mark.parametrize("fail_at", [1, 2, 3])
@pytest.mark.parametrize("strategy", ["ftp", "nextcloud", "s3", "s3-page"])
def test_fr_ent_07_records_written_twice(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, strategy: str, fail_at: int
) -> None:
    """A capture killed between a record and its state records the same URL again."""
    cases: dict[str, tuple[type[Any], str]] = {
        "ftp": (FtpState, "done"),
        "nextcloud": (NextcloudState, "done"),
        "s3": (S3State, "done"),
        "s3-page": (S3State, "set_meta"),
    }
    state, method = cases[strategy]
    original: Callable[..., None] = getattr(state, method)
    calls = {"n": 0}

    def cut(self: Any, *args: Any, **kwargs: Any) -> None:
        calls["n"] += 1
        if calls["n"] == fail_at:
            raise RuntimeError("power cut")
        original(self, *args, **kwargs)

    bodies = {"q/a.txt": b"one", "q/b.txt": b"two", "r/c.txt": b"three"}
    with (
        serve_s3(S3Config({"public": {k: S3Object(v) for k, v in bodies.items()}})) as s3,
        serve_ftp(FtpConfig(tree(bodies))) as ftp,
        serve_nextcloud(NextcloudConfig({TOKEN: ShareConfig(tree(bodies))})) as nextcloud,
    ):
        strategy_id, url, options = {
            "ftp": ("storage.ftp", f"{ftp}/", {}),
            "nextcloud": ("cloud.nextcloud.public", f"{nextcloud}/s/{TOKEN}", {}),
            # with one key a page, the request that finds the bucket and the first page are
            # the same URL
            "s3": ("storage.s3.public", f"{s3}/public/", {"page_size": 1}),
            "s3-page": ("storage.s3.public", f"{s3}/public/", {"page_size": 2}),
        }[strategy]
        monkeypatch.setattr(state, method, cut)
        with pytest.raises(RuntimeError, match="power cut"):
            run(tmp_path, strategy_id, url, **options)
        monkeypatch.undo()
        capture = saved(run(tmp_path, strategy_id, url, **options))
    check_normalizer(capture, strategy_id)
    assert len(list(iter_entities(capture))) == 6


def test_fr_ent_07_a_bucket_in_another_region(tmp_path: Path) -> None:
    """Every request is redirected: the answers are recorded under another host."""
    config = S3Config({"public": {"d/a.txt": S3Object(b"one"), "b.txt": S3Object(b"two")}})
    with serve_s3(config) as url:
        config.region = url.removeprefix("http://")
        link = url.replace("127.0.0.1", "old.example.test")
        capture = saved(run(tmp_path, "storage.s3.public", f"{link}/public/", page_size=1))
    check_normalizer(capture, "storage.s3.public")
    assert {str(e["url"]).partition("/public/")[0] for e in iter_entities(capture)} == {link}


@pytest.fixture
def capture(tmp_path: Path) -> Path:
    bodies = {"q/a.txt": b"one" * 5000, "b.bin": bytes(range(256)) * 200}
    config = S3Config({"public": {key: S3Object(body) for key, body in bodies.items()}})
    with serve_s3(config) as url:
        return saved(run(tmp_path, "storage.s3.public", f"{url}/public/"))


def warc_of(capture: Path) -> Path:
    (path,) = (capture / "data/api").glob("*.warc.gz")
    path.chmod(0o644)
    return path


@pytest.mark.parametrize("damage", ["cut", "changed", "gone"])
def test_a_damaged_warc_file_is_an_error(capture: Path, damage: str) -> None:
    """What is left of a file is not taken for all there was."""
    path = warc_of(capture)
    body = path.read_bytes()
    middle = len(body) // 2
    if damage == "cut":
        path.write_bytes(body[:middle])
    elif damage == "changed":
        path.write_bytes(body[:middle] + bytes([body[middle] ^ 0xFF]) + body[middle + 1 :])
    else:
        path.unlink()
    result = rebuild(capture)
    assert result.status == "failed", result
    assert path.name in str(result.message)


def test_a_body_that_is_not_in_the_package(capture: Path) -> None:
    manifest = json.loads((capture / "maruvan.json").read_text(encoding="utf-8"))
    listed = manifest["artifacts"]
    manifest["artifacts"] = [a for a in listed if a["path"] != "data/files/b.bin"]
    (capture / "maruvan.json").chmod(0o644)
    (capture / "maruvan.json").write_text(json.dumps(manifest), encoding="utf-8")
    result = rebuild(capture)
    assert result.status == "failed" and "data/files/b.bin" in str(result.message)


def test_a_changed_file_is_not_hashed_as_the_saved_one(tmp_path: Path) -> None:
    config = S3Config({"public": {"b.bin": S3Object(b"abc")}})
    with serve_s3(config) as url:
        capture = saved(
            run(tmp_path, "storage.s3.public", f"{url}/public/", payload_policy="files-only")
        )
    assert rebuild(capture).status == "same"
    file = capture / "data/files/b.bin"
    file.chmod(0o644)
    file.write_bytes(b"abd")
    result = rebuild(capture)
    assert result.status == "failed" and "data/files/b.bin" in str(result.message)


def test_an_option_that_is_gone_does_not_matter(capture: Path) -> None:
    manifest = json.loads((capture / "maruvan.json").read_text(encoding="utf-8"))
    manifest["strategy"]["options"]["of_an_older_version"] = 1
    (capture / "maruvan.json").chmod(0o644)
    (capture / "maruvan.json").write_text(json.dumps(manifest), encoding="utf-8")
    assert rebuild(capture).status == "same"


def test_the_index_of_records(tmp_path: Path) -> None:
    """A body in the record and a body in ``files/`` are asked for alike (FR-REC-04)."""
    data = tmp_path / "data"
    recorder = WarcRecorder(data / "api", "t", {})
    url = "https://host/a?token=secret"
    common: dict[str, Any] = {"method": "GET", "request_headers": []}
    moved = [("Location", "/b")]
    for status, target, headers, body in (
        (302, url, moved, b""),
        (200, "https://host/b", [("ETag", "x")], b"body"),
    ):
        (tmp_path / "body").write_bytes(body)
        with (tmp_path / "body").open("rb") as payload:
            recorder.write_exchange(
                **common,
                url=target,
                status=status,
                reason="R",
                http_version="HTTP/1.1",
                response_headers=headers,
                payload=payload,
                payload_length=len(body),
            )
    (data / "files").mkdir()
    (data / "files/c").write_bytes(b"large")
    sha256 = "3e3bc8dc3c0f5f4ac0a5e4e2d8f1d8f0c7b2a1d0e9f8a7b6c5d4e3f2a1b0c9d8"
    recorder.write_request_and_metadata(
        **common,
        url="https://host/c",
        fields={
            "response-status": "200 OK",
            "response-header-etag": "y: z",
            "payload-sha256": sha256,
            "payload-length": 5,
            "payload-stored-at": "data/files/c",
        },
    )
    recorder.close()
    names = [f"data/api/{path.name}" for path in recorder.files]
    manifest = {"artifacts": [{"path": n, "bytes": (tmp_path / n).stat().st_size} for n in names]}
    (tmp_path / "tmp").mkdir()
    reader = CaptureReader(
        data,
        "cap",
        "prj",
        url,
        ids=None,
        tmp=tmp_path / "tmp",
        manifest=manifest,  # type: ignore[arg-type]
    )
    with WarcIndex(reader) as index:
        answer = index.answer(url)
        assert answer is not None and answer.url == "https://host/b"
        assert (answer.ok, answer.size, answer.header("etag")) == (True, 4, "x")
        assert index.body(answer) == b"body"
        assert index.digests(answer)["md5"] == "841a2d689ad86bd1611447453c22c6fc"
        assert index.answer(url, "PROPFIND") is None
        stored = index.answer("https://host/c")
        assert stored is not None and stored.stored_at == "files/c"
        assert (stored.ok, stored.size, stored.header("ETag")) == (True, 5, "y: z")
        assert index.body(stored) == b"large"
        assert [record.type for record in index.records("response", "metadata")] == [
            "response",
            "response",
            "metadata",
        ]
    shutil.rmtree(data)
