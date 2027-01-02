"""The bandwidth limit in tests (FR-NET-07): what was counted, without the waits."""

from __future__ import annotations

from pathlib import Path

import pytest

from maruvan_core.bandwidth import BANDWIDTH_ENV, LINE
from maruvan_core.pacing import PACING_ENV, HostPacer

RATE = 100_000


class Counted:
    """A limit whose turns come at once. :attr:`bytes` are those that took a turn: the last of a
    process, fewer than a fifth of a second has, take none."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        self.bytes = 0
        monkeypatch.setenv(PACING_ENV, str(tmp_path / "pacing-of-the-limit.sqlite"))
        monkeypatch.setenv(BANDWIDTH_ENV, str(RATE))
        reserve = HostPacer.reserve

        def noted(pacer: HostPacer, target: str, interval: float) -> float:
            if target != LINE:
                return reserve(pacer, target, interval)
            self.bytes += round(interval * RATE)
            return 0.0

        monkeypatch.setattr(HostPacer, "reserve", noted)
