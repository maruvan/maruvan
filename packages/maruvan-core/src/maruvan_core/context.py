"""Job context passed to strategies."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .credentials import Credentials
from .diskspace import DiskGuard
from .events import Emitter
from .http import HttpSession
from .pacing import HostPacer
from .package import PackageWriter, sha256_file
from .previous import Previous
from .warc import MASKED_HEADERS, WarcRecorder, repair_warc
from .writing import WriteFailed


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
    resume: bool = False
    """True when continuing an interrupted capture: strategies load their saved state."""
    masked_headers: frozenset[str] = MASKED_HEADERS
    """Headers masked in WARC records of this capture (FR-REC-02, ADR-0016)."""
    project_dir: Path | None = None
    """Folder of ``project.yaml``: relative paths in strategy options resolve against it."""
    credentials: Credentials = field(default_factory=Credentials)
    """Credentials the project lists, resolved on this machine (FR-AUTH-01, ADR-0018)."""
    captures_dir: Path | None = None
    """Folder with the captures of this project: an incremental strategy reads the manifest
    of the previous capture there (read only)."""
    previous: Previous = field(default_factory=Previous)
    """What the captures before this one saw: a strategy whose list may not be whole asks the
    source about what it does not find (FR-VER-04, ADR-0049)."""
    software: list[dict[str, str]] = field(default_factory=list)
    """External tools run in this job with their versions; they go to ``software`` of the
    manifest (FR-TOOL-05). :class:`maruvan_core.tools.Tool` adds itself here."""
    pacer: HostPacer = field(default_factory=HostPacer)
    """Turns of requests to each host, shared with the other jobs and processes of Maruvan
    on this computer (FR-NET-15); the runner gives the shared one."""
    disk_guard: DiskGuard | None = None
    """Pauses the job while the disk of the package is below its reserve (FR-JOB-09); the
    HTTP session and external tools wait on it, and a strategy that writes much without
    them can ``await ctx.disk_guard.wait()`` too."""
    step_ended: bool = False
    """A step of a combined strategy is done (:meth:`end_step`): what it saved stays, also when
    the next one is refused at once."""

    async def pace(self, target: str, interval: float) -> None:
        """Wait for the turn of the host of ``target`` (a URL or ``host[:port]``): at most
        one request every ``interval`` seconds to it from all of Maruvan (FR-NET-05,
        FR-NET-15)."""
        await self.pacer.wait(target, interval)

    @property
    def write_failure(self) -> WriteFailed | None:
        """Why the capture could not write a file: the run fails with it, also when the strategy
        took it for an error of one page and went on."""
        places = (self.recorder, self.http, self.package)
        failures = [place.writes.failure for place in places if place is not None]
        return next((failure for failure in failures if failure is not None), None)

    def start_warc(self, subdir: str, prefix: str = "maruvan") -> WarcRecorder:
        """Open the WARC recorder in ``data/<subdir>/`` and attach it to the HTTP session.

        Raises :class:`~.writing.WriteFailed` when no file can be written there."""
        if self.recorder is None:
            package = self.require_package()
            directory = package.path(f"{subdir}/.keep").parent
            if self.resume:
                for existing in sorted(directory.glob(f"{prefix}-*.warc.gz")):
                    removed = repair_warc(existing)
                    if removed:
                        self.events.warning(
                            f"{existing.name}: cut {removed} bytes of a broken last record"
                        )
            self.recorder = WarcRecorder(
                directory,
                prefix,
                self.warc_info,
                masked_headers=self.masked_headers,
                suffix=self.capture_id,
                on_close=self._segment_closed,
            )
            self.http.recorder = self.recorder
            self.recorder.try_out()
        return self.recorder

    def end_step(self) -> None:
        """Close what a step of a combined strategy wrote, so that the next one may open a WARC
        recorder of its own (FR-STR-10, ADR-0064). In a resumed run it is called also when the
        step was done before.

        Raises :class:`~.writing.WriteFailed` when the step could not write a file."""
        recorder = self.recorder
        if recorder is not None:
            recorder.close()
            if recorder.writes.failure is not None:
                raise recorder.writes.failure
            package = self.require_package()
            for path in recorder.files:
                name = path.relative_to(package.data).as_posix()
                package.register(name, "warc", "application/warc")
            self.recorder = self.http.recorder = None
        self.step_ended = True

    def _segment_closed(self, path: Path) -> None:
        """Announce a finished WARC file: an outside script may copy it away (D4)."""
        package = self.require_package()
        relative = path.relative_to(package.root).as_posix()
        size = path.stat().st_size
        self.events.emit(
            "log",
            level="info",
            message=f"WARC segment closed: {relative} ({size} bytes)",
            data={
                "warc_segment": {
                    "path": relative,
                    "location": str(path),
                    "bytes": size,
                    "sha256": sha256_file(path),
                }
            },
        )

    def require_package(self) -> PackageWriter:
        if self.package is None:
            raise RuntimeError("this operation needs a package; it is not available in --dry-run")
        return self.package
