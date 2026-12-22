"""`maruvan verify`: integrity check of capture packages (FR-STO-06, FR-AGT-03)."""

from __future__ import annotations

import json
import shutil
from collections.abc import Iterator
from pathlib import Path

import bagit
import pytest
from typer.testing import CliRunner

from http_server import serve
from maruvan_cli.app import app
from maruvan_core.package import TAG_FILES, encode_manifest_path, sha256_file
from maruvan_core.runner import RunRequest, run_project
from maruvan_core.verify import verify_capture

runner = CliRunner()


@pytest.fixture(scope="module")
def base_url() -> Iterator[str]:
    with serve() as url:
        yield url


def write_project(directory: Path, url: str, name: str = "report") -> Path:
    path = directory / f"{name}.yaml"
    path.write_text(
        f'maruvan: "1.0"\nkind: project\nname: {name}\n'
        f"title: Annual report\ndescription: A file published on the site.\n"
        f"target:\n  url: {url}\n  type: file\n  scope: file\n"
        f"strategy:\n  id: file.http\n",
        encoding="utf-8",
    )
    return path


def capture(directory: Path, url: str, storage: Path, name: str = "report") -> Path:
    result = run_project(
        RunRequest(path=write_project(directory, url, name), storage_root=storage, http_backoff=0)
    )
    assert result.exit_code == 0, result.message
    assert result.capture_dir is not None
    for file in result.capture_dir.rglob("*"):
        if file.is_file():
            file.chmod(0o644)  # a finished package is read-only (FR-STO-15); tests damage it
    return result.capture_dir


@pytest.fixture
def bag(tmp_path: Path, base_url: str) -> Path:
    return capture(tmp_path, f"{base_url}/file.bin", tmp_path / "storage")


def payload_file(bag: Path) -> Path:
    return next(p for p in sorted((bag / "data").rglob("*")) if p.is_file())


def kinds(bag: Path) -> list[str]:
    return [p.kind for p in verify_capture(bag).problems]


def bagit_valid(bag: Path) -> bool:
    try:
        bagit.Bag(str(bag)).validate()
    except bagit.BagError:
        return False
    return True


def test_fr_sto_06_intact_capture_is_valid(bag: Path) -> None:
    report = verify_capture(bag)
    assert report.valid, report.problems
    assert report.capture_id and report.capture_id.startswith("cap_")
    assert report.files > 0
    info = (bag / "bag-info.txt").read_text(encoding="utf-8")
    assert f"Payload-Oxum: {report.bytes}.{report.files}" in info
    assert bagit_valid(bag)


def test_fr_sto_06_changed_file(bag: Path) -> None:
    target = payload_file(bag)
    target.write_bytes(target.read_bytes() + b"x")
    assert "changed" in kinds(bag)
    assert "oxum" in kinds(bag)
    assert not bagit_valid(bag)


def test_fr_sto_06_same_size_change_is_caught(bag: Path) -> None:
    target = payload_file(bag)
    body = bytearray(target.read_bytes())
    body[0] ^= 0xFF
    target.write_bytes(bytes(body))
    assert kinds(bag) == ["changed"]
    assert not bagit_valid(bag)


def test_fr_sto_06_missing_file(bag: Path) -> None:
    target = payload_file(bag)
    relpath = target.relative_to(bag).as_posix()
    target.unlink()
    report = verify_capture(bag)
    assert [(p.kind, p.path) for p in report.problems] == [("missing", relpath)]
    assert not bagit_valid(bag)


def test_fr_sto_06_extra_file(bag: Path) -> None:
    (bag / "data" / "planted.txt").write_text("not from the capture", encoding="utf-8")
    report = verify_capture(bag)
    assert [(p.kind, p.path) for p in report.problems] == [("extra", "data/planted.txt")]
    assert not bagit_valid(bag)


def test_fr_sto_06_changed_tag_file(bag: Path) -> None:
    manifest = bag / "maruvan.json"
    manifest.write_text(manifest.read_text(encoding="utf-8") + " ", encoding="utf-8")
    report = verify_capture(bag)
    assert [(p.kind, p.path) for p in report.problems] == [("changed", "maruvan.json")]


def test_fr_sto_06_not_a_bag(tmp_path: Path) -> None:
    assert kinds(tmp_path) == ["format"]
    (tmp_path / "bagit.txt").write_text("BagIt-Version: 1.0\n", encoding="utf-8")
    assert kinds(tmp_path) == ["format"]


def test_fr_sto_06_unsafe_manifest_paths(bag: Path) -> None:
    manifest = bag / "manifest-sha256.txt"
    lines = manifest.read_text(encoding="utf-8")
    manifest.write_text(
        lines + f"{'0' * 64}  ../outside.txt\n{'0' * 64}  bag-info.txt\n", encoding="utf-8"
    )
    problems = [(p.kind, p.path) for p in verify_capture(bag).problems]
    assert ("unsafe_path", "../outside.txt") in problems
    assert ("unsafe_path", "bag-info.txt") in problems


def test_fr_sto_06_malformed_manifest_line(bag: Path) -> None:
    manifest = bag / "manifest-sha256.txt"
    manifest.write_text(manifest.read_text(encoding="utf-8") + "garbage\n", encoding="utf-8")
    assert "format" in kinds(bag)


def test_manifest_paths_are_percent_encoded() -> None:
    assert encode_manifest_path("data/a%b\r\n.txt") == "data/a%25b%0D%0A.txt"


def rename_payload(bag: Path, new_name: str, encode: bool) -> None:
    """Rename a payload file and rewrite both manifests, as a bag writer would."""
    target = payload_file(bag)
    renamed = target.with_name(new_name)
    target.rename(renamed)
    old = target.relative_to(bag).as_posix()
    new = renamed.relative_to(bag).as_posix()
    manifest = bag / "manifest-sha256.txt"
    text = manifest.read_text(encoding="utf-8")
    manifest.write_text(
        text.replace(old, encode_manifest_path(new) if encode else new), encoding="utf-8"
    )
    (bag / "tagmanifest-sha256.txt").write_text(
        "".join(f"{sha256_file(bag / name)}  {name}\n" for name in TAG_FILES), encoding="utf-8"
    )


def test_fr_sto_06_percent_in_file_name(bag: Path) -> None:
    """RFC 8493 encodes ``%`` as ``%25``; bagit-python 1.8 does not decode it, so no cross-check."""
    rename_payload(bag, "50%25 off.bin", encode=True)
    assert "50%2525 off.bin" in (bag / "manifest-sha256.txt").read_text(encoding="utf-8")
    report = verify_capture(bag)
    assert report.valid, report.problems


def test_fr_sto_06_percent_written_by_bagit_python(bag: Path) -> None:
    """A bag from bagit-python keeps ``%`` literal in the manifest; verify accepts it."""
    rename_payload(bag, "50%25 off.bin", encode=False)
    report = verify_capture(bag)
    assert report.valid, report.problems
    assert bagit_valid(bag)


# --- CLI ---


def verify_cli(storage: Path, *args: str) -> tuple[int, dict[str, object]]:
    result = runner.invoke(app, ["verify", *args, "--storage", str(storage), "--json"])
    return result.exit_code, json.loads(result.stdout) if result.stdout.strip() else {}


def test_fr_agt_03_cli_by_project_capture_id_and_path(bag: Path, tmp_path: Path) -> None:
    storage = tmp_path / "storage"
    code, report = verify_cli(storage, "report")
    assert code == 0 and report["valid"] is True
    captures = report["captures"]
    assert isinstance(captures, list) and len(captures) == 1
    capture_id = captures[0]["capture_id"]
    assert captures[0]["path"] == str(bag)

    assert verify_cli(storage, capture_id)[0] == 0
    code, report = verify_cli(storage, str(bag), capture_id)
    assert code == 0
    assert isinstance(report["captures"], list) and len(report["captures"]) == 1


def test_fr_agt_03_cli_reports_damage_with_exit_5(bag: Path, tmp_path: Path) -> None:
    payload_file(bag).write_bytes(b"")
    code, report = verify_cli(tmp_path / "storage", "report")
    assert code == 5
    assert report["valid"] is False
    captures = report["captures"]
    assert isinstance(captures, list)
    assert "changed" in [p["kind"] for p in captures[0]["problems"]]


def test_fr_agt_03_cli_all(tmp_path: Path, base_url: str) -> None:
    storage = tmp_path / "storage"
    first = capture(tmp_path, f"{base_url}/file.bin", storage, "one")
    capture(tmp_path, f"{base_url}/file.bin", storage, "two")
    code, report = verify_cli(storage, "--all")
    assert code == 0
    assert isinstance(report["captures"], list) and len(report["captures"]) == 2

    shutil.rmtree(first / "data")
    code, report = verify_cli(storage, "--all")
    assert code == 5
    assert isinstance(report["captures"], list)
    assert [c["valid"] for c in report["captures"]] == [False, True]


def test_cli_all_on_empty_storage(tmp_path: Path) -> None:
    code, report = verify_cli(tmp_path / "empty", "--all")
    assert code == 0
    assert report == {"valid": True, "captures": []}


@pytest.mark.parametrize(
    "args",
    [[], ["--all", "report"], ["nosuchproject"], ["cap_00000000000000000000000000"]],
)
def test_cli_usage_errors_exit_2(bag: Path, tmp_path: Path, args: list[str]) -> None:
    result = runner.invoke(app, ["verify", *args, "--storage", str(tmp_path / "storage")])
    assert result.exit_code == 2, result.output


def test_cli_human_output(bag: Path, tmp_path: Path) -> None:
    result = runner.invoke(app, ["verify", "report", "--storage", str(tmp_path / "storage")])
    assert result.exit_code == 0, result.output
    assert f"{bag}: ok (" in result.stdout
