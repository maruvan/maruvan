"""The lock of a project whose run was killed (FR-PRJ-14, FR-JOB-06)."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

from maruvan_core.errors import ConflictError
from maruvan_core.storage import Storage, pid_alive


def test_fr_prj_14_the_lock_of_a_killed_run_is_taken_over(tmp_path: Path) -> None:
    lock = tmp_path / ".lock"
    with subprocess.Popen([sys.executable, "-c", "input()"], stdin=subprocess.PIPE) as run:
        lock.write_text(str(run.pid), encoding="utf-8")
        assert pid_alive(run.pid)
        with pytest.raises(ConflictError, match="already running"), Storage.lock(tmp_path):
            pass
        assert lock.exists()
        run.kill()
        run.wait(30)
        # on Windows this test still has the process open, and it can be asked about
        assert not pid_alive(run.pid)
        with Storage.lock(tmp_path):
            assert lock.read_text(encoding="utf-8") == str(os.getpid())
    assert not lock.exists()


def test_a_process_that_never_was() -> None:
    assert pid_alive(os.getpid())
    assert not pid_alive(999999999)
