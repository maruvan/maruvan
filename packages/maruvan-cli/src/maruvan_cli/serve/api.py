"""What the pages of ``maruvan serve`` can ask for, without a word about HTTP (ADR-0010).

Every function takes and gives the models of :mod:`.models`; :mod:`.routes` binds them to
paths. They call the same functions of the core as the commands: a project saved from the
interface is a project file of the storage, and its capture is a ``maruvan run`` of it
(FR-PRJ-07).
"""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

from maruvan_core import __version__
from maruvan_core.catalog import (
    Catalog,
    capture_row_of,
    damaged_captures,
    events_after,
    find_listed,
    list_collections,
    open_job_of,
    page_jobs,
    page_projects,
    project_captures,
    request_cancel,
    request_pause,
    request_resume,
    sync_project,
)
from maruvan_core.catalog.jobs import ACTIVE, STATES, WAITING
from maruvan_core.cite import as_bibtex, as_csl, as_text, citation
from maruvan_core.describe import describe
from maruvan_core.detect import PROBE_DEADLINE_S
from maruvan_core.diskspace import configured_reserve, disk_space
from maruvan_core.drafts import Choice, default_name, draft_project, locale_language
from maruvan_core.errors import ConflictError, MaruvanError, UsageError
from maruvan_core.export import MANIFEST, capture_summary, personal_data_warnings
from maruvan_core.location import StorageWatch
from maruvan_core.package import UNFINISHED
from maruvan_core.project import ProjectFileError, load_project
from maruvan_core.registry import discover_strategies
from maruvan_core.rename import renamed_to
from maruvan_core.runner import RunRequest as CaptureRequest
from maruvan_core.runner import run_project
from maruvan_core.storage import DEFAULT_COLLECTION, Storage
from maruvan_core.transfer import InvalidProject, ProjectExists, store_project
from maruvan_core.viewer import replay_assets

from ..worker import queue_options
from .detections import Detections
from .events import Hub, event_document, job_document
from .failures import ApiError, NotFound, failure_of
from .models import (
    CancelRequest,
    CaptureDetail,
    Citation,
    Collections,
    Detection,
    DetectRequest,
    Job,
    JobDetail,
    JobQuery,
    Jobs,
    JobsQuery,
    Language,
    Problem,
    ProjectCreated,
    ProjectDetail,
    ProjectRequest,
    Projects,
    ProjectsQuery,
    RunRequest,
    Session,
    SessionRequest,
    Started,
    Status,
    StorageStatus,
    Strategies,
    UnfinishedCapture,
    View,
    ViewRequest,
)
from .views import Views

GROUPS: dict[str, tuple[str, ...]] = {
    "all": (),
    "open": ACTIVE,
    "attention": WAITING,
    "finished": tuple(state for state in STATES if state not in (*ACTIVE, *WAITING)),
}
MAX_NAME = 60


class Api:
    def __init__(
        self,
        catalog: Catalog,
        watch: StorageWatch,
        hub: Hub,
        views: Views,
        detections: Detections,
        *,
        workers: int,
        worker_running: Callable[[], bool],
        exchange: Callable[[str], str | None],
    ) -> None:
        self.catalog = catalog
        self.watch = watch
        self.root = watch.root
        self.storage = Storage(watch.root)
        self.hub = hub
        self.views = views
        self.detections = detections
        self.workers = workers
        self.worker_running = worker_running
        self.exchange = exchange
        self.language: Language = "ru" if locale_language() == "ru" else "en"

    def ready(self) -> None:
        """Stop a request that needs the storage while its disk is away (FR-STO-14)."""
        problem = self.watch.problem()
        if problem is not None:
            raise problem

    # --- the session and the server ----------------------------------------------------

    def session(self, body: SessionRequest) -> Session:
        """Give the token for the code in the address the browser was opened with. A code
        works once and for a short time."""
        token = self.exchange(body.code)
        if token is None:
            raise ApiError(
                401, "unauthorized", "the code was used or is too old: run maruvan serve again"
            )
        return Session(token=token)

    def status(self) -> Status:
        """The state of the server and of the storage."""
        problem = self.watch.problem()
        space = None if problem else disk_space(self.root)
        damaged: list[str] = []
        if problem is None:
            damaged = [str(row["capture_id"]) for row in damaged_captures(self.catalog, self.root)]
        return Status(
            version=__version__,
            language=self.language,
            storage=StorageStatus(
                path=str(self.root),
                available=problem is None,
                message=None if problem is None else str(problem),
                free=space.free if space else None,
                total=space.total if space else None,
                low=space is not None and configured_reserve() != 0 and space.short,
            ),
            replay=replay_assets() is not None,
            workers=self.workers,
            worker_running=self.worker_running(),
            detect_timeout_s=PROBE_DEADLINE_S,
            damaged=damaged,
        )

    # --- detection and strategies ------------------------------------------------------

    def detect(self, body: DetectRequest) -> Detection:
        """Start to recognize a link. The event ``detect.finished`` tells when it is done."""
        return self.detections.start(
            body.url.strip(),
            language=body.language or self.language,
            tls_verify=body.tls_verify,
        )

    def get_detection(self, detection_id: str) -> Detection:
        """A detection: its state and, when it is done, what can be saved and how."""
        return self.detections.get(detection_id)

    def cancel_detection(self, detection_id: str) -> Detection:
        """Stop a detection (FR-UI-02)."""
        return self.detections.cancel(detection_id)

    def strategies(self) -> Strategies:
        """The installed strategies with the JSON Schemas of their options."""
        return Strategies.model_validate({"strategies": describe()["strategies"]})

    # --- projects ----------------------------------------------------------------------

    def projects(self, query: ProjectsQuery) -> Projects:
        """Projects, the last captured first."""
        items, cursor = page_projects(
            self.catalog,
            limit=query.limit,
            cursor=query.cursor,
            query=query.q,
            collection=query.collection,
        )
        return Projects.model_validate({"projects": items, "next_cursor": cursor})

    def collections(self) -> Collections:
        """Collections that have projects."""
        return Collections.model_validate({"collections": list_collections(self.catalog)})

    def project(self, project_id: str) -> ProjectDetail:
        """A project with its captures, the newest first."""
        row, folder = self._project(project_id)
        try:
            data = load_project(folder / "project.yaml").data
        except ProjectFileError:
            data = {}  # edited by hand and broken: its captures are still there
        target, strategy = data.get("target") or {}, data.get("strategy") or {}
        job = None
        job_id = open_job_of(self.catalog, project_id)
        if job_id is not None:
            job = self._job(job_id)
        return ProjectDetail.model_validate(
            {
                **row,
                "title": data.get("title") or row["title"],
                "description": data.get("description"),
                "scope": target.get("scope"),
                "options": strategy.get("options") or {},
                "limits": data.get("limits") or {},
                "folder": str(folder),
                "captures": project_captures(self.catalog, project_id),
                "unfinished": _unfinished(folder),
                "job": job,
            }
        )

    def create_project(self, body: ProjectRequest) -> ProjectCreated:
        """Make a project from a detection and save it. The project file is the one that
        ``maruvan project new`` would write."""
        detection = self.detections.result(body.detection_id)
        candidate = next(
            (c for c in detection["candidates"] if c["candidate_id"] == body.candidate_id), None
        )
        if candidate is None:
            raise UsageError(f"detection {body.detection_id} has no {body.candidate_id!r}")
        if not any(s["strategy_id"] == body.strategy_id for s in candidate["strategies"]):
            raise UsageError(f"strategy {body.strategy_id!r} does not apply to this resource")
        title = (body.title or "").strip() or None
        name = (body.name or "").strip() or default_name(candidate, title)
        collection = (body.collection or "").strip() or None
        text = draft_project(
            detection,
            Choice(candidate, body.strategy_id),
            name=name,
            title=title,
            description=(body.description or "").strip() or None,
            collection=collection,
            options=body.options or None,
            language=body.language or self.language,
            made_by="maruvan serve",
        )
        strategies = {entry.strategy.id: entry.strategy for entry in discover_strategies()}
        try:
            stored = store_project(self.storage, text, strategies)
        except ConflictError as exc:
            raise self._exists(exc, collection or DEFAULT_COLLECTION, name) from None
        registered = stored.registered
        sync_project(self.catalog, self.root, registered.directory)
        job, failure = None, None
        if body.run:
            try:
                job = self._queue(registered.id, registered.directory, fresh=False)
            except (ApiError, MaruvanError) as exc:
                failure = failure_of(exc)[1]
        self.hub.emit("project.updated", {"project_id": registered.id})
        row, _ = self._project(registered.id)
        return ProjectCreated.model_validate(
            {
                "project": row,
                "problems": [Problem(**p.to_dict()) for p in stored.problems],
                "job": job,
                "run_error": failure,
            }
        )

    def run_project(self, project_id: str, body: RunRequest) -> Started:
        """Queue a new capture of a project."""
        _, folder = self._project(project_id)
        return Started(job=self._queue(project_id, folder, fresh=body.fresh))

    # --- captures ----------------------------------------------------------------------

    def capture(self, capture_id: str) -> CaptureDetail:
        """Where a capture came from, how complete it is and how to check and cite it."""
        row, folder = self._capture(capture_id)
        manifest: dict[str, Any] = json.loads((folder / MANIFEST).read_text(encoding="utf-8"))
        project = manifest["project"]
        artifacts = manifest.pop("artifacts", None) or []
        cited = citation(folder)
        return CaptureDetail.model_validate(
            {
                **row,
                "project": project["name"],
                "project_title": project.get("title") or project["name"],
                "collection": folder.parents[3].name,
                "url": project.get("canonical_url") or project.get("input_url"),
                "folder": str(folder),
                "files": len(artifacts),
                "manifest_sha256": cited.manifest_sha256,
                "manifest": manifest,
                "citation": Citation(
                    text=as_text(cited), bibtex=as_bibtex(cited), csl=as_csl(cited)
                ),
                "warnings": personal_data_warnings(folder),
            }
        )

    def view(self, capture_id: str, body: ViewRequest) -> View:
        """Open a capture (FR-VIEW-01): the address of its page, for an iframe or a tab."""
        _, folder = self._capture(capture_id)
        return self.views.open(capture_id, folder, body.mode, body.language or self.language)

    # --- jobs --------------------------------------------------------------------------

    def jobs(self, query: JobsQuery) -> Jobs:
        """Jobs, the newest first."""
        rows, more, _ = page_jobs(
            self.catalog, limit=query.limit, before=query.cursor, states=GROUPS[query.group]
        )
        return Jobs(
            jobs=[job_document(row) for row in rows],
            next_cursor=rows[-1]["job_id"] if more else None,
        )

    def job(self, job_id: str, query: JobQuery) -> JobDetail:
        """A job and its journal."""
        row, events = self._events(job_id, query.after, query.limit)
        return JobDetail(
            job=job_document(row),
            events=[
                event_document({**event, "seq": seq, "job_id": job_id}) for seq, event in events
            ],
        )

    def pause_job(self, job_id: str) -> Started:
        """Stop a job and keep what was saved, to go on later (FR-JOB-14)."""
        return self._change(job_id, lambda: request_pause(self.catalog, job_id))

    def resume_job(self, job_id: str) -> Started:
        """Queue a paused job again, or one that stopped at a limit."""
        return self._change(job_id, lambda: request_resume(self.catalog, job_id, self.root))

    def cancel_job(self, job_id: str, body: CancelRequest) -> Started:
        """Stop a job for good."""
        return self._change(
            job_id, lambda: request_cancel(self.catalog, job_id, discard=body.discard)
        )

    # ------------------------------------------------------------------------------------

    def _change(self, job_id: str, change: Callable[[], object]) -> Started:
        self._job(job_id)  # not found, before a usage error
        change()
        self.hub.look()
        return Started(job=self._job(job_id))

    def _events(
        self, job_id: str, after: int | None, limit: int
    ) -> tuple[dict[str, Any], list[tuple[int, dict[str, Any]]]]:
        try:
            return events_after(self.catalog, job_id, after, limit=limit)
        except UsageError:
            raise NotFound(f"no job {job_id!r}") from None

    def _job(self, job_id: str) -> Job:
        return job_document(self._events(job_id, None, 1)[0])

    def _project(self, project_id: str) -> tuple[dict[str, Any], Path]:
        row = find_listed(self.catalog, project_id)
        if row is None:
            raise NotFound(f"no project {project_id!r}")
        folder = (self.root / row["file_path"]).parent
        if not (folder / "project.yaml").is_file():
            raise NotFound(f"the folder of project {project_id} is gone: {folder}")
        return row, folder

    def _capture(self, capture_id: str) -> tuple[dict[str, Any], Path]:
        row = capture_row_of(self.catalog, capture_id)
        if row is None:
            raise NotFound(f"no capture {capture_id!r}")
        folder = self.root / row["path"]
        if not (folder / MANIFEST).is_file():
            raise NotFound(f"the folder of capture {capture_id} is gone: {folder}")
        return row, folder

    def _queue(self, project_id: str, folder: Path, *, fresh: bool) -> Job:
        """Queue a capture as ``maruvan run NAME --queue`` does."""
        open_job = open_job_of(self.catalog, project_id)
        if open_job is not None:
            raise ApiError(
                409,
                "job_open",
                f"the project has the job {open_job}: wait for it, resume it or cancel it",
                job_id=open_job,
            )
        path = folder / "project.yaml"
        result = run_project(
            CaptureRequest(
                path=path, storage_root=self.root, queue=queue_options(path, fresh=fresh)
            )
        )
        if result.job_id is None or result.exit_code != 0:
            if result.problems:
                raise InvalidProject(result.problems)
            message = result.message or "the capture could not be queued"
            raise ApiError(422, result.error_class or "error", message)
        self.hub.look()
        return self._job(result.job_id)

    def _exists(self, exc: ConflictError, collection: str, name: str) -> ApiError:
        """A conflict of names with a free name to offer. The project of that name is the
        first thing to offer, as it may be the same resource."""
        details: dict[str, Any] = {"collection": collection, "name": name}
        if isinstance(exc, ProjectExists):
            sync_project(self.catalog, self.root, self.storage.project_dir(collection, name))
            found = find_listed(self.catalog, collection=collection, name=name)
            details["project_id"] = None if found is None else found["project_id"]
        number = 2
        while True:
            free = f"{name[: MAX_NAME - len(str(number)) - 1].rstrip('-')}-{number}"
            taken = self.storage.project_dir(collection, free).exists()
            if not taken and renamed_to(self.storage, collection, free) is None:
                break
            number += 1
        return ApiError(409, "project_exists", str(exc), free_name=free, **details)


def _unfinished(project_dir: Path) -> UnfinishedCapture | None:
    """The newest capture that a run left unfinished and that the next run goes on with."""
    folders = sorted((project_dir / "captures").glob(f"*{UNFINISHED[0]}"))
    if not folders:
        return None
    return UnfinishedCapture.model_validate(capture_summary(folders[-1]))
