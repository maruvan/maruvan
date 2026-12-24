"""The log file of ``maruvan serve``: JSON Lines with levels, rotated, without secrets
(NFR-MAINT-07)."""

from __future__ import annotations

import json
import logging
import stat
import sys
import threading
from pathlib import Path
from typing import Any

import pytest

from maruvan_cli import logfile
from maruvan_cli.logfile import LOG_ENV, log_path, logging_to_file

log = logging.getLogger("maruvan_cli.test")


def lines(path: Path) -> list[dict[str, Any]]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def test_nfr_maint_07_lines_with_levels_and_without_secrets(
    capfd: pytest.CaptureFixture[str],
) -> None:
    before = logging.getLogger().handlers[:]
    with logging_to_file() as path:
        assert path == log_path()
        log.info("a job started", extra={"data": {"job_id": "job_1"}})
        log.warning("no answer from https://user:pa55@example.org/?api_key=s3cret&page=2")
        logging.getLogger("httpx").info("GET https://example.org/")  # requests are not logged
        try:
            raise ValueError("cannot read https://example.org/?token=s3cret")
        except ValueError:
            log.exception("unexpected error")
    assert logging.getLogger().handlers == before
    log.warning("after the server stopped")

    assert path is not None
    started, warning, error = lines(path)
    assert (started["level"], started["logger"]) == ("info", "maruvan_cli.test")
    assert started["data"] == {"job_id": "job_1"} and started["ts"].endswith("Z")
    assert warning["level"] == "warning" and "page=2" in warning["message"]
    assert error["level"] == "error" and "ValueError: cannot read" in error["traceback"]
    text = path.read_text(encoding="utf-8")
    assert "s3cret" not in text and "pa55" not in text
    if sys.platform != "win32":
        assert stat.S_IMODE(path.stat().st_mode) == 0o600
    terminal = capfd.readouterr().err
    assert "WARNING: no answer" in terminal and "a job started" not in terminal


def test_nfr_maint_07_the_file_is_rotated(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(logfile, "MAX_BYTES", 2_000)
    with logging_to_file() as path:
        for number in range(200):
            log.info("line %d", number)
    assert path is not None
    files = sorted(path.parent.iterdir())
    assert [file.name for file in files] == ["serve.log", *(f"serve.log.{n}" for n in range(1, 5))]
    assert all(file.stat().st_size <= 2_000 for file in files)
    assert lines(path)[-1]["message"] == "line 199"
    # the next run goes on with the same file
    with logging_to_file():
        log.info("again")
    assert [line["message"] for line in lines(path)[-2:]] == ["line 199", "again"]


@pytest.mark.filterwarnings("ignore::pytest.PytestUnhandledThreadExceptionWarning")
def test_nfr_maint_07_an_error_that_ends_a_thread_is_logged() -> None:
    def broken() -> None:
        raise RuntimeError("the thread broke")

    with logging_to_file() as path:
        thread = threading.Thread(target=broken, name="maruvan-events")
        thread.start()
        thread.join()
    assert path is not None
    (line,) = lines(path)
    assert line["message"] == "maruvan-events failed" and "the thread broke" in line["traceback"]


def test_nfr_maint_07_a_log_that_cannot_be_written_stops_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capfd: pytest.CaptureFixture[str]
) -> None:
    (tmp_path / "file").write_text("", encoding="utf-8")
    monkeypatch.setenv(LOG_ENV, str(tmp_path / "file" / "logs"))
    with logging_to_file() as path:
        assert path is None
        log.warning("still on the terminal")
    errors = capfd.readouterr().err
    assert "no log file" in errors and "still on the terminal" in errors
