"""Secrets in URLs never reach the terminal, logs or the event stream (FR-AUTH-04, FR-REC-02)."""

from __future__ import annotations

import io
import json
import logging

import pytest

from maruvan_cli import app as cli
from maruvan_cli.console import DEBUG, Console, configure_logging, reset_logging
from maruvan_core.events import json_lines_sink

SECRET = "not-a-real-key-0123456789"
URL = f"https://www.googleapis.com/drive/v3/files?key={SECRET}&fields=files"


def test_fr_auth_04_debug_log_of_httpx_is_masked() -> None:
    stream = io.StringIO()
    configure_logging(Console(stream, verbosity=DEBUG, tty=False))
    try:
        logging.getLogger("httpx").info(
            'HTTP Request: %s %s "%s %d %s"', "GET", URL, "HTTP/1.1", 200, "OK"
        )
    finally:
        reset_logging()
    text = stream.getvalue()
    assert "HTTP Request: GET https://www.googleapis.com/drive/v3/files?key=" in text
    assert SECRET not in text


def test_fr_auth_04_events_and_progress_line_are_masked() -> None:
    stream = io.StringIO()
    console = Console(stream, verbosity=DEBUG, tty=False, interval=0)
    console({"event": "log", "level": "debug", "message": f"GET {URL}"})
    console({"event": "progress", "phase": "files", "done": 1, "current": URL})
    console.close()
    assert SECRET not in stream.getvalue()
    assert "key=" in stream.getvalue()


def test_fr_auth_04_json_event_stream_is_masked() -> None:
    stream = io.StringIO()
    json_lines_sink(stream)({"event": "progress", "current": URL, "nested": {"urls": [URL]}})
    event = json.loads(stream.getvalue())
    assert SECRET not in stream.getvalue()
    assert event["current"].startswith("https://www.googleapis.com/drive/v3/files?key=")


@pytest.mark.parametrize("debug", [False, True])
def test_fr_auth_04_unexpected_error_is_masked(
    debug: bool, capsys: pytest.CaptureFixture[str]
) -> None:
    try:
        raise RuntimeError(f"failed to fetch {URL}")
    except RuntimeError as exc:
        cli._report_unexpected(exc, debug=debug, json_output=True)
    out, err = capsys.readouterr()
    assert SECRET not in out and SECRET not in err
    assert "unexpected error: RuntimeError: failed to fetch https://" in json.loads(out)["message"]
