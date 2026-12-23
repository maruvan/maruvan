"""What the API of ``maruvan serve`` takes and gives. The OpenAPI description, and the client
of the pages made from it (ADR-0004), come from these models.

A request with an unknown field is refused. An answer has only the fields named here: what
the catalog keeps for itself, such as leases, does not leave the server.
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

Language = Literal["ru", "en"]
Theme = Literal["system", "light", "dark"]
MAX_PAGE = 200
MAX_EVENTS = 1000


class Body(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Document(BaseModel):
    # an answer always has all its fields, and the description says so
    model_config = ConfigDict(extra="ignore", json_schema_serialization_defaults_required=True)


# --- errors ----------------------------------------------------------------------------


class Problem(Document):
    """What is wrong with one field of a request or of the project made from it."""

    path: str
    message: str
    severity: Literal["error", "warning"] = "error"


class Failure(Document):
    code: str = Field(
        description="What went wrong, for the pages to say in the language of the user: the "
        "error class of a job, or not_found, invalid_request, unauthorized, project_exists, "
        "job_open, busy."
    )
    message: str = Field(description="The details, in English.")
    exit_code: int | None = Field(
        default=None, description="The exit code of the CLI for the same error."
    )
    problems: list[Problem] = []
    details: dict[str, Any] = Field(
        default={},
        description="project_exists: project_id, name, collection and free_name; job_open: job_id.",
    )


class ErrorDocument(Document):
    error: Failure


# --- the session and the server --------------------------------------------------------


class SessionRequest(Body):
    code: str = Field(description="The code after #code= in the address the browser was given.")


class Session(Document):
    token: str = Field(description="For the header Authorization: Bearer of every other request.")


class StorageStatus(Document):
    path: str
    available: bool
    message: str | None = Field(description="Why the storage cannot be used now.")
    free: int | None = Field(description="Free bytes on its disk.")
    total: int | None
    low: bool = Field(description="Captures pause until there is more free space (FR-JOB-09).")


class Status(Document):
    version: str
    language: Language = Field(
        description="What the user chose, else the language of the computer."
    )
    theme: Theme
    storage: StorageStatus
    replay: bool = Field(description="ReplayWeb.page is installed: saved sites can be replayed.")
    workers: int = Field(description="Captures that run at the same time.")
    worker_running: bool = Field(description="False while the queue is not worked on.")
    detect_timeout_s: float = Field(description="The longest time a detection takes, about.")
    damaged: list[str] = Field(description="Captures whose last integrity check failed.")


class PreferencesRequest(Body):
    language: Language | None = None
    theme: Theme | None = None


class Preferences(Document):
    language: Language
    theme: Theme


# --- detection and strategies ----------------------------------------------------------


class DetectRequest(Body):
    url: str = Field(min_length=1, max_length=8000)
    tls_verify: bool = Field(
        default=True,
        description="False: detect again without the check when the certificate fails it.",
    )


class LanguageQuery(Body):
    language: Language | None = Field(
        default=None, description="The language of the texts; without it, that of the user."
    )


class Draft(Document):
    """Name, title and description of a project for one candidate, for the user to change."""

    name: str
    title: str
    description: str


class Detection(Document):
    detection_id: str
    url: str
    state: Literal["running", "done", "failed", "cancelled"]
    started_at: str
    error: Failure | None = None
    result: dict[str, Any] | None = Field(
        default=None, description="A document of the schema urn:maruvan:schema:detection:1.0."
    )
    drafts: dict[str, Draft] = Field(default={}, description="By candidate_id.")


class Strategy(Document):
    id: str
    version: str
    title: dict[str, str]
    description: dict[str, str]
    pros: dict[str, list[str]]
    cons: dict[str, list[str]]
    resource_types: list[str]
    capabilities: list[str]
    experimental: bool
    available: bool
    unavailable_reason: str | None = None
    options_schema: dict[str, Any]


class Strategies(Document):
    strategies: list[Strategy]


# --- jobs ------------------------------------------------------------------------------


class JobProgress(Document):
    phase: str | None = None
    done: int | float | None = None
    total: int | float | None = None
    bytes: int | None = None
    current: str | None = None
    message: str | None = None


class Job(Document):
    job_id: str
    kind: Literal["capture", "verify"]
    state: str
    stopping: Literal["pause", "discard", "cancel"] | None = Field(
        default=None, description="The user asked to stop a running job, and it did not stop yet."
    )
    project_id: str | None
    project: str | None = Field(description="The name of the project.")
    project_title: str | None
    collection: str | None
    attempts: int
    exit_code: int | None
    message: str | None
    error: dict[str, Any] | None = Field(description="class, for the pages to name, and message.")
    progress: JobProgress | None
    capture_id: str | None
    created_at: str
    started_at: str | None
    finished_at: str | None


class JobEvent(Document):
    seq: int
    job_id: str
    ts: str
    event: str
    level: str | None = None
    message: str | None = None
    data: dict[str, Any] = {}


class JobsQuery(Body):
    group: Literal["all", "open", "attention", "finished"] = Field(
        default="all",
        description="open: queued and running; attention: paused, or stopped at a limit and "
        "waiting for the user; finished: the others.",
    )
    limit: int = Field(default=50, ge=1, le=MAX_PAGE)
    cursor: str | None = None


class Jobs(Document):
    jobs: list[Job]
    next_cursor: str | None


class JobQuery(Body):
    after: int | None = Field(
        default=None, ge=0, description="Only events after this seq; without it, the last ones."
    )
    limit: int = Field(default=200, ge=1, le=MAX_EVENTS)


class JobLimit(Document):
    """The limit a job stopped at (FR-JOB-16)."""

    option: str = Field(description="The option of the strategy, such as max_pages.")
    kind: Literal["count", "bytes", "duration"]
    value: int | str | None = Field(
        description="Its value now: a number, bytes, or a duration such as 12h."
    )


class JobDetail(Document):
    job: Job
    events: list[JobEvent]
    limit: JobLimit | None = Field(
        default=None, description="Only for a job that waits because it reached a limit."
    )


class ResumeRequest(Body):
    limit: int | str | None = Field(
        default=None, description="A higher value of the limit the job stopped at."
    )


class CancelRequest(Body):
    discard: bool = Field(
        default=False,
        description="Move what was saved to the trash instead of keeping it to go on later.",
    )


# --- captures --------------------------------------------------------------------------


class Integrity(Document):
    checked_at: str
    valid: bool
    problems: int
    first_problems: list[dict[str, Any]] = []


class Capture(Document):
    capture_id: str
    project_id: str
    job_id: str | None
    status: Literal["complete", "partial", "failed"]
    strategy: str | None
    started_at: str | None
    finished_at: str | None
    bytes: int
    stats: dict[str, Any] = Field(description="stats of maruvan.json: entities, errors, …")
    coverage: dict[str, Any] = Field(description="coverage of maruvan.json: complete, skipped, …")
    integrity: Integrity | None


class UnfinishedCapture(Document):
    """What an interrupted run left; the next run of the project goes on with it."""

    capture_id: str | None
    strategy: str | None
    started_at: str | None


class Citation(Document):
    text: str
    bibtex: str
    csl: dict[str, Any]


class CaptureDetail(Capture):
    project: str
    project_title: str
    collection: str
    url: str | None
    folder: str = Field(description="The folder of the package on this computer.")
    files: int
    manifest_sha256: str
    manifest: dict[str, Any] = Field(description="maruvan.json without its list of files.")
    citation: Citation
    personal_data: list[Literal["credentials", "import"]] = Field(
        description="Why it may hold personal data of other people (FR-EXP-08): it was made "
        "with a login, or it is an import of a personal archive."
    )


class ViewRequest(Body):
    mode: Literal["auto", "replay", "static"] = Field(
        default="auto", description="replay: the saved site; static: its content as plain pages."
    )
    language: Language | None = None


class View(Document):
    capture_id: str
    url: str = Field(description="The path of the page for an iframe or a new tab.")
    mode: Literal["replay", "static"]
    can_replay: bool = Field(description="The capture has a web copy.")
    replay_missing: bool = Field(
        description="A web copy is shown as plain pages: ReplayWeb.page is not installed."
    )


# --- projects --------------------------------------------------------------------------


class LatestCapture(Document):
    capture_id: str
    status: str
    finished_at: str | None


class OpenJob(Document):
    job_id: str
    state: str


class Project(Document):
    project_id: str
    collection: str
    name: str
    title: str
    url: str | None
    resource_type: str | None
    strategy: str | None
    last_capture_at: str | None


class ProjectItem(Project):
    captures: int
    bytes: int = Field(description="The size of all its captures.")
    latest: LatestCapture | None
    job: OpenJob | None = Field(description="Its job that waits, runs or needs the user.")


class ProjectsQuery(Body):
    q: str | None = Field(default=None, max_length=500)
    collection: str | None = None
    limit: int = Field(default=50, ge=1, le=MAX_PAGE)
    cursor: str | None = None


class Projects(Document):
    projects: list[ProjectItem]
    next_cursor: str | None


class Collection(Document):
    name: str
    projects: int


class Collections(Document):
    collections: list[Collection]


class ProjectDetail(Project):
    description: str | None
    scope: str | None
    options: dict[str, Any]
    limits: dict[str, Any]
    folder: str
    captures: list[Capture]
    unfinished: UnfinishedCapture | None
    job: Job | None


class ProjectRequest(Body):
    detection_id: str
    candidate_id: str
    strategy_id: str
    options: dict[str, Any] = {}
    name: str | None = None
    title: str | None = None
    description: str | None = None
    collection: str | None = None
    language: Language | None = Field(
        default=None, description="The language of a title and a description that are not given."
    )
    run: bool = Field(default=True, description="Save it now.")


class ProjectCreated(Document):
    project: Project
    problems: list[Problem] = Field(description="Warnings about the project file.")
    job: Job | None
    run_error: Failure | None = Field(
        default=None, description="The project is stored, but its capture could not be queued."
    )


class RunRequest(Body):
    fresh: bool = Field(
        default=False, description="Start again instead of going on with an interrupted capture."
    )


class Started(Document):
    job: Job
