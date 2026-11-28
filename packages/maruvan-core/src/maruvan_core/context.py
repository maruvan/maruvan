"""Job context passed to strategies."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from .events import Emitter
from .http import HttpSession
from .package import PackageWriter
from .warc import WarcRecorder


@dataclass
class JobContext:
    project_id: str
    capture_id: str
    http: HttpSession
    events: Emitter
    package: PackageWriter | None = None
    recorder: WarcRecorder | None = None
    network: dict[str, Any] = field(default_factory=dict)

    warc_info: dict[str, str] = field(default_factory=dict)

    def start_warc(self, subdir: str, prefix: str = "maruvan") -> WarcRecorder:
        """Open the WARC recorder in ``data/<subdir>/`` and attach it to the HTTP session."""
        if self.recorder is None:
            package = self.require_package()
            self.recorder = WarcRecorder(
                package.path(f"{subdir}/.keep").parent, prefix, self.warc_info
            )
            self.http.recorder = self.recorder
        return self.recorder

    def require_package(self) -> PackageWriter:
        if self.package is None:
            raise RuntimeError("this operation needs a package; it is not available in --dry-run")
        return self.package
