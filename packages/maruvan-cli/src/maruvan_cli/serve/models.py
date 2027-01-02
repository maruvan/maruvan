"""What the API of ``maruvan serve`` takes and gives. The OpenAPI description, and the client
of the pages made from it (ADR-0004), come from these models.

A request with an unknown field is refused. An answer has only the fields named here: what
the catalog keeps for itself, such as leases, does not leave the server.
"""

from __future__ import annotations

from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from maruvan_core.languages import Language

Theme = Literal["system", "light", "dark"]
MAX_PAGE = 200
MAX_EVENTS = 1000
MAX_MARKS = 500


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
    line: int | None = Field(default=None, description="Where it is in the project file, from 1.")
    column: int | None = None


class Failure(Document):
    code: str = Field(
        description="What went wrong, for the pages to say in the language of the user: the "
        "error class of a job, or not_found, invalid_request, unauthorized, project_exists, "
        "job_open, file_changed, busy, unknown_file, empty_file, bad_list, no_links, bad_file, "
        "no_space, too_many_files."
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


class BatchRequest(Body):
    text: str = Field(
        min_length=1,
        max_length=500_000,
        description="Links, one in a line. Empty lines and comments (#) are left out, and a link "
        "that is there twice is taken once.",
    )
    tls_verify: bool = Field(default=True, description="As for one link.")


class AgainRequest(Body):
    detection_ids: list[str] = Field(min_length=1, max_length=500)
    tls_verify: bool = Field(default=True, description="As for one link.")


class BatchChoice(Document):
    """A way to save a link that a policy chose."""

    candidate_id: str
    strategy_id: str
    options: dict[str, Any] = Field(description="Those that the policy needs.")


class BatchChoices(Document):
    """What the policies choose (FR-RUL-03) among the ways that work here: without a login and
    without a tool that is not installed. None: there is no such way."""

    recommended: BatchChoice | None
    warc_only: BatchChoice | None


class KnownProject(Document):
    project_id: str
    title: str


class BatchLink(Document):
    """A link of a batch: a detection, which GET /detect/{detection_id} gives in full."""

    detection_id: str
    url: str
    line: int
    state: Literal["running", "done", "failed", "cancelled"]
    error: Failure | None
    result: dict[str, Any] | None = Field(
        description="The document of the detection without what only its own page shows."
    )
    choices: BatchChoices | None = Field(description="None until it is done.")
    project: KnownProject | None = Field(description="Made from this link here.")
    known: dict[str, KnownProject] = Field(
        description="Projects that the storage has for the same address, by candidate_id."
    )


class Batch(Document):
    batch_id: str
    state: Literal["running", "done"]
    started_at: str
    links: list[BatchLink]


# --- files that were dropped on the page (FR-UI-14) ------------------------------------


class UploadFile(Body):
    name: str = Field(min_length=1, max_length=1000)
    bytes: int = Field(ge=0)


class UploadsRequest(Body):
    """Files that the page has, before it sends one of them."""

    files: list[UploadFile] = Field(min_length=1, description="At most 500.")


class Upload(Document):
    upload_id: str
    name: str
    bytes: int
    kind: Literal["links", "archive", "package"] | None = Field(
        description="What it is for, by its name: a list of links, a web archive or a package of "
        "Maruvan. None: Maruvan does not take it."
    )
    state: Literal["waiting", "receiving", "ready", "failed", "used"] = Field(
        description="waiting: for its content. ready: to be imported. used: imported, or a list "
        "that gave its links."
    )
    error: Failure | None
    links: list[str] | None = Field(description="Those of a list, each of them once.")


class Uploads(Document):
    files: list[Upload]
    needed: int = Field(
        description="Bytes that the disk needs for a moment to import all of them: for the copies "
        "and for what is made from them."
    )
    free: int = Field(description="Bytes that are free above the reserve.")
    fits: bool


class ImportRequest(Body):
    upload_ids: list[str] = Field(min_length=1, description="At most 500.")
    together: bool = Field(
        default=False,
        description="All web archives as one project: the files of one crawl. Otherwise each of "
        "them is a project.",
    )


class ImportItem(Document):
    """A project made from web archives, or a package."""

    names: list[str] = Field(description="The files.")
    kind: Literal["archive", "package"]
    state: Literal["waiting", "running", "done", "failed", "cancelled"]
    phase: Literal["copying", "checking"] | None = Field(description="Of a package.")
    done: int = Field(description="Bytes of the phase.")
    total: int
    error: Failure | None
    project: KnownProject | None
    new_project: bool
    present: bool = Field(description="The storage had this capture already.")
    capture_id: str | None = Field(description="Of a package.")
    job_id: str | None = Field(description="The capture that reads the web archives.")
    warnings: list[str] = Field(description="In English.")


class Import(Document):
    import_id: str
    state: Literal["running", "done"]
    items: list[ImportItem]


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
    origin: str = Field(description="Who asked for it: run, queue, mcp, schedule, verify.")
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
    incremental: bool = Field(description="Only what is new or changed was asked for.")
    created_at: str
    not_before: str | None = Field(description="Until when a queued job waits.")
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
    saved: bool = Field(default=False, description="Also count the size of what is saved so far.")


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
    saved_bytes: int | None = Field(
        default=None,
        description="With `saved`: the size of the unfinished capture, which a cancel with "
        "`discard` moves to the trash.",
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


# --- schedules -------------------------------------------------------------------------


class ScheduleWindow(Body):
    start: str = Field(description="HH:MM, in the local time of the computer that runs Maruvan.")
    end: str


class ScheduleRequest(Body):
    """The whole schedule of a project: what is not given has its default. Either every or
    cron."""

    every: str | None = Field(default=None, description="30m, 6h, 1d, 2w or 1mo.")
    cron: str | None = Field(default=None, description="Five fields of crontab, in local time.")
    mode: Literal["full", "incremental"] | None = None
    full_after: int | None = Field(
        default=None, description="A full capture after this many incremental ones."
    )
    window: ScheduleWindow | None = Field(default=None, description="When a run may start.")
    catch_up: bool | None = Field(
        default=None, description="false: runs missed while the computer was off are left out."
    )


class ScheduleSection(Document):
    every: str | None = None
    cron: str | None = None
    mode: str | None = None
    full_after: int | None = None
    window: dict[str, str] | None = Field(default=None, description="start and end, HH:MM.")
    catch_up: bool | None = None


class Schedule(Document):
    project_id: str
    project: str = Field(description="The name of the project.")
    collection: str
    title: str
    schedule: ScheduleSection | None = Field(description="null: it runs only on request.")
    paused: bool
    problem: str | None = Field(description="Why it cannot run, in English.")
    next_run_at: str | None
    last_run_at: str | None = Field(description="When the last run by the schedule was due.")
    last_job_id: str | None
    note: str | None = Field(description="Why the last run that was due did not start, in English.")


class Schedules(Document):
    schedules: list[Schedule] = Field(description="The next to run first.")


# --- templates -------------------------------------------------------------------------


class Template(Document):
    """What new projects of one kind have in common (FR-PRJ-11)."""

    name: str
    title: dict[str, str] = Field(description="By language.")
    description: dict[str, str] | None
    own: bool = Field(description="Made by the user, not built in.")
    types: list[str] = Field(
        description="Resource types that it suits, website for website.wordpress too; any if empty."
    )
    strategy: str | None
    options: dict[str, Any] = Field(description="Options of its strategy.")
    collection: str | None
    schedule: ScheduleSection | None
    sections: list[str] = Field(description="What else of the project file it fills in.")


class Templates(Document):
    templates: list[Template] = Field(description="Those without errors, by name.")


# --- captures --------------------------------------------------------------------------


Change = Literal["new", "changed", "gone", "returned", "missing"]


class DiffCounts(Document):
    new: int
    changed: int
    gone: int
    returned: int
    missing: int = Field(description="Not there, but the next capture decides if it is gone.")


class NotificationsQuery(Body):
    unread: bool = Field(default=False, description="Only those that are not read.")
    every: bool = Field(
        default=False,
        description="Also the captures that found a change which no rule of their project names.",
    )
    project_id: str | None = None
    limit: int = Field(default=20, ge=1, le=MAX_PAGE)
    cursor: str | None = None


class Notification(Document):
    """What happened while nobody looked (FR-SCH-04)."""

    notification_id: str | None = Field(
        description="null: a capture with changes that the rules do not name."
    )
    kind: Literal["changes", "failed", "damaged"]
    at: str
    since: str = Field(description="Of failed: when the first of these runs failed.")
    read: bool
    project_id: str
    project: str = Field(description="The name of the project.")
    collection: str
    title: str
    capture_id: str | None = Field(description="null too when the capture was deleted since.")
    before: str | None = Field(description="The capture that it was compared with.")
    changes: DiffCounts | None
    counted: int | None = Field(
        description="How many of the changed objects count by the share of their text; null: all."
    )
    job_id: str | None
    state: str | None = Field(description="Of failed: failed or awaiting_input.")
    message: str | None = Field(description="Why it failed, or what is damaged, in English.")
    times: int = Field(description="How many runs in a row failed.")


class Notifications(Document):
    notifications: list[Notification] = Field(description="The newest first.")
    unread: int = Field(description="Of the whole storage.")
    next_cursor: str | None


class ReadRequest(Body):
    ids: list[str] | None = Field(
        default=None, max_length=MAX_PAGE, description="null: all of them."
    )


class NotifyRulesRequest(Body):
    """All rules of a project; null: never told."""

    new: int | None = Field(default=None, ge=1, description="From so many new objects on.")
    changed: int | None = Field(default=None, ge=1)
    gone: int | None = Field(default=None, ge=1)
    text: int | None = Field(
        default=None,
        ge=1,
        le=100,
        description="An object of which only the text changed counts from this share of its words "
        "on, in percent.",
    )
    failed: bool = Field(default=True, description="Whether a scheduled run that fails is told.")


class NotifyRules(Document):
    """What a project tells the user."""

    new: int | None
    changed: int | None
    gone: int | None
    text: int | None
    failed: bool
    own: bool = Field(
        description="false: it has no rules, so it tells of everything when it has a schedule, "
        "and of nothing without one."
    )


KeepCount = Annotated[int, Field(ge=1)] | Literal["all"] | None


class KeepRequest(Body):
    """The rules for the captures that stay (FR-SCH-06); at least one of the first five."""

    last: int | None = Field(default=None, ge=1, description="The last captures, this many.")
    daily: KeepCount = Field(
        default=None,
        description="The last capture of a day, for so many days that have one, or all.",
    )
    weekly: KeepCount = None
    monthly: KeepCount = None
    yearly: KeepCount = None
    only_copies: bool = Field(
        default=True, description="A capture that has the last copy of something stays too."
    )


class KeptCapture(Document):
    capture_id: str
    goes: bool = Field(description="It goes to the trash after the next capture.")
    reasons: list[str] = Field(
        description="Why it stays: the names of the rules, or only_copies, annotated, proof (it "
        "alone says what is gone) or needed (an incremental capture stands on it)."
    )
    objects: int = Field(description="With only_copies and proof: of how many objects.")


class Keep(Document):
    """Which captures of a project stay."""

    own: bool = Field(description="false: the project has no rules, so all captures stay.")
    last: int | None
    daily: KeepCount
    weekly: KeepCount
    monthly: KeepCount
    yearly: KeepCount
    only_copies: bool
    captures: list[KeptCapture] = Field(description="Of a project with rules.")
    bytes: int = Field(description="The size of those that go.")
    blocked: str | None = Field(description="Why none goes now, whatever the rules say.")


class Integrity(Document):
    checked_at: str
    valid: bool
    problems: int
    first_problems: list[dict[str, Any]] = []


CaptureMode = Literal["full", "incremental"]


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
    changes: DiffCounts | None = Field(
        description="How many objects are not as the captures before had them; all are new in the "
        "first capture. None: not compared yet, or damaged."
    )
    mode: CaptureMode | None = Field(
        description="incremental: it has only what is new or changed, and needs the captures "
        "before it for the rest (FR-VER-02). None: the capture does not say."
    )
    parent_capture_id: str | None = Field(
        description="Of an incremental capture: the one it goes on from."
    )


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


# --- two captures side by side (FR-DIFF-01…03) -----------------------------------------


class DiffQuery(Body):
    change: Change | None = None
    kind: str | None = Field(default=None, description="A kind of entities, such as page.")
    limit: int = Field(default=30, ge=1, le=100)
    cursor: str | None = None


class DiffTextQuery(Body):
    kind: str
    native_id: str


class DiffRun(Document):
    op: Literal["same", "removed", "added"]
    text: str


class DiffText(Document):
    places: list[list[DiffRun]] = Field(
        description="Where the text differs, each place with a few words around it."
    )
    cut: bool = Field(description="There is more than this.")


class DiffSide(Document):
    capture_id: str
    started_at: str | None
    status: str | None
    strategy: str | None
    checked: bool = Field(
        description="It says what it checked. What is gone can be known only from such a capture."
    )


class DiffFile(Document):
    size: int | None
    sha256: str


class DiffVersion(Document):
    """A version of an object and the capture that has it, which may be one before the
    compared one."""

    capture_id: str
    entity_id: str | None = Field(description="None: the capture that has it is not here.")
    title: str | None
    file: DiffFile | None
    available: bool = Field(description="The capture that has it is in the storage.")


class DiffAttachment(Document):
    kind: str
    native_id: str
    title: str | None


class DiffAttachments(Document):
    added: list[DiffAttachment]
    removed: list[DiffAttachment]


DiffField = Literal["title", "text", "content", "attachments"]


class DiffItem(DiffText):
    change: Change
    kind: str
    native_id: str
    url: str | None
    title: str | None
    snippet: str | None = Field(description="The beginning of the text of what has no title.")
    created_at: str | None
    before: DiffVersion | None = Field(description="None: there was none, or nobody saved it.")
    after: DiffVersion | None
    fields: list[DiffField] = Field(
        default=[], description="What differs between the two versions."
    )
    attachments: DiffAttachments | None = None


class ObjectName(Document):
    """What tells a page, a message or a file from the others of its project, in all captures."""

    kind: str
    native_id: str


class MarksRequest(Body):
    objects: list[ObjectName] = Field(max_length=MAX_MARKS)


ObjectState = Literal["there", "missing", "gone"]


class Mark(Document):
    """What all captures of a project together say of an object (FR-VIEW-24)."""

    state: ObjectState = Field(
        description="At the time of the last capture. missing: not there, but the next capture "
        "decides if it is gone."
    )
    changed_at: str | None = Field(
        description="When the capture with its last version was made. None: it was never changed."
    )
    deleted_detected_at: str | None = Field(
        description="When the first capture that did not find it was made; it may have been "
        "deleted at any time since the one before."
    )
    turns: int = Field(description="How often it was found changed, gone, back or missing.")


class Marks(Document):
    marks: list[Mark | None] = Field(
        description="In the order of the objects; None for one that no capture knows."
    )


class ObjectQuery(Body):
    kind: str
    native_id: str


class ObjectEvent(DiffText):
    """What a capture found out about an object; one that found it as it was has no event."""

    event: Literal["new", "changed", "gone", "returned", "missing", "seen"] = Field(
        description="seen: it was there, but only this capture could say so, or save it."
    )
    capture_id: str
    started_at: str | None
    version: DiffVersion | None = Field(description="None: this capture saved no other version.")
    fields: list[DiffField] = Field(
        default=[], description="What differs from the version before it."
    )
    attachments: DiffAttachments | None = None


class ObjectSummary(ObjectName):
    state: ObjectState
    url: str | None
    title: str | None
    snippet: str | None = Field(description="The beginning of the text of what has no title.")
    created_at: str | None
    first_seen_at: str | None
    changed_at: str | None
    deleted_detected_at: str | None


class ObjectHistory(ObjectSummary):
    last_seen_at: str | None
    events: list[ObjectEvent] = Field(description="The newest first.")
    damaged: int = Field(description="Damaged captures, which take no part.")


class StateQuery(Body):
    state: ObjectState | None = None
    kind: str | None = Field(default=None, description="A kind of entities, such as page.")
    limit: int = Field(default=30, ge=0, le=100, description="0: only the counts.")
    cursor: str | None = None


class StateItem(ObjectSummary):
    version: DiffVersion | None = Field(description="The last one that was saved by then.")


class StateCounts(Document):
    there: int
    missing: int
    gone: int


class CaptureState(Document):
    """A project at the time of a capture, as the captures up to it tell (FR-VER-06)."""

    at: DiffSide
    counts: StateCounts
    kinds: dict[str, StateCounts]
    total: int = Field(description="How many fit the filters.")
    items: list[StateItem]
    next_cursor: str | None
    damaged: int = Field(description="Damaged captures up to this one, which take no part.")


class TimelineNumbers(Document):
    counts: StateCounts = Field(description="What the project had at that time.")
    changes: DiffCounts = Field(description="What this capture found.")


class TimelineCapture(TimelineNumbers):
    capture_id: str
    started_at: str | None
    checked: bool = Field(
        description="It says what it checked. What is gone can be known only from such a capture."
    )
    kinds: dict[str, TimelineNumbers]


class Timeline(Document):
    """How many objects a project had at each of its captures (FR-DIFF-04)."""

    captures: list[TimelineCapture] = Field(description="The oldest first, without damaged ones.")
    damaged: int


class Picture(Document):
    file_url: str
    width: int
    height: int
    whole: bool = Field(description="It shows the page down to its end.")


class PagePictures(Document):
    """The screenshots of a page in two captures (FR-DIFF-05)."""

    url: str | None = Field(description="The address that was asked for.")
    title: str | None
    same: bool = Field(description="Both files are the same.")
    before: Picture | None
    after: Picture | None


class CaptureDiff(Document):
    project_id: str
    earlier: DiffSide
    later: DiffSide
    counts: DiffCounts
    kinds: dict[str, DiffCounts]
    total: int = Field(description="How many fit the filters.")
    items: list[DiffItem]
    next_cursor: str | None
    damaged: int = Field(description="Damaged captures in between, which take no part.")
    screenshots: list[PagePictures] = Field(
        description="Pages that a browser recorded, whether something differs or not. Only the "
        "first page of the list has them."
    )


# --- an open capture --------------------------------------------------------------------


ViewMode = Literal["feed", "files", "posts", "videos", "replay", "static"]


class ViewRequest(Body):
    mode: ViewMode | Literal["auto"] = Field(
        default="auto",
        description="feed: the messages of a channel; files: folders and files; posts: the "
        "posts and pages of a site from its CMS; videos: a channel, a playlist or a video; "
        "replay: the saved site; static: its content as plain pages. auto takes the first of them "
        "that suits the capture.",
    )
    language: Language | None = None
    item: str | None = Field(
        default=None,
        description="An entity to open the capture at, such as a found page. One of another "
        "capture of the project stands for the same object in this one.",
    )
    page: str | None = Field(
        default=None, description="An address to open the saved site at, when there is no item."
    )


class View(Document):
    capture_id: str
    url: str | None = Field(
        description="The path of the page for an iframe or a new tab. None for a feed, for "
        "files, for posts and for videos, which the interface shows itself."
    )
    mode: ViewMode
    item: str | None = Field(description="The entity it opened at, always one of this capture.")
    missing: bool = Field(description="The capture does not have the item or the page.")
    can_feed: bool = Field(description="The capture is of a channel or a chat.")
    can_files: bool = Field(
        description="The capture is of a folder, a storage or a file, or of a site with saved "
        "documents."
    )
    can_posts: bool = Field(description="The capture is of a site through its CMS.")
    can_videos: bool = Field(description="The capture is of videos.")
    can_replay: bool = Field(description="The capture has a web copy.")
    replay_missing: bool = Field(
        description="A web copy is shown as plain pages: ReplayWeb.page is not installed."
    )


# --- the feed of a channel (FR-VIEW-20..26) --------------------------------------------

FeedKind = Literal["photo", "video", "audio", "document", "sticker", "link", "poll"]
MediaKind = Literal["photo", "video", "audio", "document", "sticker", "other"]
DAY = r"^\d{4}-\d{2}-\d{2}$"


class FeedFilter(Body):
    q: str | None = Field(default=None, max_length=1000, description="As maruvan search has it.")
    kind: FeedKind | None = None
    since: str | None = Field(default=None, pattern=DAY)
    until: str | None = Field(default=None, pattern=DAY)
    thread: str = Field(default="", description="A message: only the comments to it.")


class FeedQuery(FeedFilter):
    offset: int = Field(default=0, ge=0)
    limit: int = Field(default=40, ge=1, le=100)
    newest: bool = Field(default=False, description="The newest messages first.")


class FeedPlaceQuery(FeedFilter):
    item: str | None = Field(default=None, description="A message, a comment or a medium.")
    day: str | None = Field(default=None, pattern=DAY)
    newest: bool = False


class FeedMediaQuery(Body):
    kind: MediaKind
    offset: int = Field(default=0, ge=0)
    limit: int = Field(default=60, ge=1, le=100)


class FeedRun(Document):
    text: str
    marks: list[Literal["bold", "italic", "underline", "strike", "code", "found"]]
    href: str | None
    item: str | None = Field(description="The message of this capture that the link opens.")


class FeedBlock(Document):
    kind: Literal["text", "quote", "code"]
    runs: list[FeedRun]


class FeedMedia(Document):
    id: str | None
    url: str | None = Field(description="Of the saved file, on an origin of its own.")
    kind: MediaKind
    type: str = Field(description="As the source names it, such as voice.")
    state: Literal["saved", "cut", "lost", "missing"] = Field(
        description="cut: only the beginning was saved; lost: the file is gone from the capture; "
        "missing: it was not saved."
    )
    reason: str | None
    name: str | None
    program: bool = Field(description="The file runs something when it is opened.")
    place: list[float] | None = Field(description="Latitude and longitude.")
    mime: str | None
    size: int | None
    duration: float | None


class FeedReply(Document):
    item: str | None = Field(description="None: the capture does not have the message.")
    url: str | None
    author: str | None
    text: str | None
    kind: MediaKind | None = Field(description="What was in it besides text.")


class FeedForward(Document):
    name: str | None
    url: str | None
    item: str | None


class FeedLink(Document):
    url: str | None
    site: str | None
    title: str | None
    description: str | None
    image: str | None
    item: str | None


class FeedPollOption(Document):
    text: str
    votes: int | None
    share: int | None = Field(description="Per cent.")


class FeedPoll(Document):
    question: str
    options: list[FeedPollOption]
    votes: int | None


class FeedReaction(Document):
    name: str = Field(description="Empty for the emoji that a channel made itself.")
    count: int


class FeedItem(Document):
    id: str
    kind: Literal["message", "comment"]
    messages: list[str] = Field(description="More than one for an album.")
    objects: list[ObjectName] = Field(description="The same messages in all captures.")
    url: str | None
    created_at: str | None
    edited: bool
    edited_at: str | None
    author: str | None
    text: list[FeedBlock]
    media: list[FeedMedia]
    reply: FeedReply | None
    forwarded: FeedForward | None
    link: FeedLink | None
    poll: FeedPoll | None
    service: str | None = Field(
        description="What happened, for a message that the source made itself; empty when the "
        "text says it."
    )
    pinned: bool
    views: int | None
    forwards: int | None
    reactions: list[FeedReaction]
    comments: int = Field(description="How many of them were saved.")


class FeedPage(Document):
    total: int = Field(description="Of the messages that the filter leaves.")
    offset: int
    items: list[FeedItem]


class FeedPlace(Document):
    item: str
    thread: str | None = Field(description="The message it is a comment to.")
    offset: int | None = Field(description="None: the filter leaves it out.")


class FeedDay(Document):
    day: str
    items: int


class FeedDays(Document):
    days: list[FeedDay]


class FeedPicture(Document):
    item: str
    created_at: str | None
    media: FeedMedia


class FeedGallery(Document):
    total: int
    offset: int
    media: list[FeedPicture]


class FeedAbout(Document):
    id: str | None
    title: str | None
    username: str | None
    url: str | None
    verified: bool
    description: list[FeedBlock]
    subscribers: int | None
    captured_at: str | None = Field(description="When the subscribers were counted.")
    avatar: str | None
    messages: int
    comments: int
    first_day: str | None
    last_day: str | None
    counts: dict[str, int] = Field(description="Messages by what can be filtered for.")
    media: dict[str, int] = Field(description="Saved media by kind.")


# --- folders and files (FR-VIEW-30..33) -------------------------------------------------

FileSort = Literal["name", "size", "date", "type"]
FileType = Literal[
    "folder",
    "image",
    "video",
    "audio",
    "pdf",
    "document",
    "table",
    "slides",
    "text",
    "archive",
    "program",
    "other",
]


class FileOrder(Body):
    sort: FileSort = "name"
    reverse: bool = False


class FileListQuery(FileOrder):
    folder: str = Field(default="", description="Empty: what is in no folder.")
    q: str | None = Field(
        default=None, max_length=1000, description="Words of a name, looked for in all folders."
    )
    type: FileType | None = Field(default=None, description="Only files of this type.")
    offset: int = Field(default=0, ge=0)
    limit: int = Field(default=50, ge=1, le=100)


class FileFoldersQuery(Body):
    parent: str = ""


class FileItemQuery(FileOrder):
    item: str = Field(description="A file or a folder.")
    type: FileType | None = Field(
        default=None, description="Its place and the next ones are among files of this type."
    )


class FileContentQuery(Body):
    item: str


class FilePlace(Document):
    id: str
    name: str


class FileEntry(Document):
    id: str
    objects: list[ObjectName] = Field(
        description="The file in all captures; empty for what the source does not name."
    )
    name: str
    type: FileType
    mime: str | None
    size: int | None = Field(description="Of a folder: of all saved files in it.")
    date: str | None = Field(description="The last change, or the only date the source gives.")
    folders: int | None = Field(description="Of a folder: the folders right in it.")
    files: int | None = Field(description="Of a folder: the files in it, at any depth.")
    state: Literal["saved", "lost", "record", "missing", "extra", "away"] | None = Field(
        description="lost: the file is gone from the capture; record: its content is in a WARC "
        "file and is taken from there; missing: it was not saved; extra: the package has it and "
        "its manifest does not; away: it did not change since the capture that has it, and that "
        "one is not in the storage. None for a folder, unless it was not read."
    )
    held_by: str | None = Field(
        default=None,
        description="The earlier capture that has the content of a file that did not change since; "
        "None: it is in this one.",
    )
    reason: str | None
    differs: bool = Field(description="The checksum is not the one that the source gave.")
    ending: str = Field(description="Of the name of the file, as pdf; a title may not have it.")
    program: bool = Field(description="The file runs something when it is opened.")
    picture: bool = Field(description="A browser can draw it.")
    path: list[FilePlace] = Field(description="The folders it is in, for the results of a search.")
    role: str | None = Field(description="What a file of the package is for, as warc or log.")
    file_url: str | None = Field(
        description="Of the saved file, on an origin of its own; ?download saves it."
    )


class FileList(Document):
    total: int
    offset: int
    entries: list[FileEntry]


class FileFolder(Document):
    id: str
    name: str
    folders: int


class FileFolders(Document):
    total: int = Field(description="More than are listed, for a very wide folder.")
    folders: list[FileFolder]


class FileChecksum(Document):
    name: str
    value: str


class FileOwner(Document):
    id: str
    kind: Literal["post", "page"]
    name: str | None


class RecordPlace(Document):
    """A record of a WARC file of the package."""

    file: str
    record: str


class FileDetail(FileEntry):
    url: str | None = Field(description="Of the original.")
    description: str | None
    author: str | None
    created_at: str | None
    edited_at: str | None
    address: str | None = Field(description="The path at the source.")
    listed_size: int | None = Field(description="What the source said.")
    saved_as: str | None = Field(description="The path in the package.")
    sha256: str | None
    owner: FileOwner | None = Field(description="The post of a site that the file belongs to.")
    source_checksums: list[FileChecksum]
    match: bool | None = Field(description="None: nothing to compare with.")
    preview: Literal[
        "image", "video", "audio", "pdf", "markdown", "table", "text", "records", "log", "none"
    ] = Field(description="records and log: a WARC file and the job log, in the package only.")
    record: RecordPlace | None = Field(description="The WARC record that it was made from.")
    format: str | None = Field(description="Of a file of the package: its schema.")
    others: list[FileEntry] = Field(description="Other forms of the same document.")
    place: int | None = Field(description="In the list of its folder.")
    previous: FilePlace | None
    next: FilePlace | None
    entity: dict[str, Any] = Field(description="Everything the capture knows of it.")


class FileNode(Document):
    kind: Literal[
        "text",
        "heading",
        "code",
        "quote",
        "list",
        "item",
        "table",
        "row",
        "cell",
        "caption",
        "image",
        "video",
        "audio",
        "rule",
    ]
    runs: list[FeedRun]
    children: list[FileNode]
    level: int
    ordered: bool
    start: int
    header: bool
    columns: int = Field(description="How many of them a cell takes.")
    rows: int
    item: str | None = Field(description="Of a picture, a film or a sound.")
    file_url: str | None = None


class FileContent(Document):
    kind: Literal["text", "markdown", "table"]
    encoding: str
    cut: bool = Field(description="Only the beginning is here.")
    size: int = Field(description="Bytes of the file that were read.")
    text: str | None
    nodes: list[FileNode]
    rows: list[list[str]]


class FilesAway(Document):
    capture_id: str
    files: int


class FilesAbout(Document):
    start: str | None = Field(description="The only folder or file at the top, if there is one.")
    folders: int
    files: int
    saved: int
    bytes: int
    differ: int = Field(description="Files whose checksum is not the one of the source.")
    unchanged: int = Field(
        default=0, description="Files that an earlier capture has, because they did not change."
    )
    away: list[FilesAway] = Field(
        default=[], description="How many of them are in captures that are not in the storage."
    )
    types: dict[FileType, int] = Field(description="How many files of each type there are.")


# --- the package (FR-VIEW-60, FR-VIEW-61) -----------------------------------------------


class PackageMain(FilePlace):
    role: str


class PackageAbout(FilesAbout):
    main: list[PackageMain] = Field(description="The manifest, the project file and the job log.")


class PackageLogQuery(Body):
    part: Literal["all", "messages", "problems"] = Field(
        default="all", description="messages: without progress; problems: warnings and errors."
    )
    offset: int = Field(default=0, ge=0)
    limit: int = Field(default=100, ge=1, le=200)


class LogEvent(Document):
    seq: int
    ts: str | None
    event: str
    level: str | None
    message: str | None
    data: dict[str, Any]


class PackageLog(Document):
    total: int
    offset: int
    counts: dict[Literal["all", "messages", "problems"], int]
    events: list[LogEvent]


class RecordFilter(Body):
    file: str = Field(description="The path of a WARC file in the package.")
    q: str | None = Field(default=None, max_length=1000, description="Words of an address.")
    type: str | None = Field(default=None, max_length=40, description="As response or request.")


class RecordListQuery(RecordFilter):
    offset: int = Field(default=0, ge=0)
    limit: int = Field(default=50, ge=1, le=100)


class RecordQuery(RecordFilter):
    record: str = Field(description="Its WARC-Record-ID, or offset:N.")


class RecordContentQuery(Body):
    file: str
    record: str


class RecordEntry(Document):
    record: str
    offset: int = Field(description="Its place in the file, in bytes.")
    type: str
    url: str | None
    address: str | None = Field(description="The url, if it can be a link.")
    method: str | None = Field(description="Of a request.")
    status: int | None = Field(description="Of an HTTP answer.")
    mime: str | None
    size: int = Field(description="Of the content, without the headers.")
    date: str | None


class RecordList(Document):
    total: int
    offset: int
    types: dict[str, int] = Field(description="How many records of each type the file has.")
    damaged: bool = Field(description="The file could not be read to its end.")
    records: list[RecordEntry]


class RecordHeader(Document):
    name: str
    value: str


class RecordSame(Document):
    """The record that has the content of a revisit."""

    url: str
    date: str | None
    record: RecordEntry | None = Field(description="None: it is not in this file.")


class RecordDetail(RecordEntry):
    headers: list[RecordHeader]
    http_line: str | None
    http_headers: list[RecordHeader]
    name: str = Field(description="For the content as a file.")
    program: bool = Field(description="The file runs something when it is opened.")
    preview: Literal[
        "image", "video", "audio", "pdf", "markdown", "table", "text", "records", "log", "none"
    ]
    file_url: str | None = Field(description="Of the content; None when there is none.")
    stored_at: str | None = Field(description="The file of the package that has the content.")
    same_as: RecordSame | None
    related: list[RecordEntry] = Field(description="Those that go with it, as a request.")
    place: int = Field(description="In the list.")
    previous: RecordEntry | None
    next: RecordEntry | None


# --- the posts of a site (FR-VIEW-40, FR-VIEW-41, FR-VIEW-43) ---------------------------

PostKind = Literal["post", "page"]
TermKind = Literal["category", "tag", "author"]


class PostFilter(Body):
    q: str | None = Field(default=None, max_length=1000, description="As maruvan search has it.")
    category: str | None = Field(
        default=None, description="Its id; the categories inside it count too."
    )
    tag: str | None = None
    author: str | None = None
    since: str | None = Field(default=None, pattern=DAY)
    until: str | None = Field(default=None, pattern=DAY)
    oldest: bool = Field(default=False, description="The oldest posts first.")


class PostListQuery(PostFilter):
    kind: PostKind = "post"
    offset: int = Field(default=0, ge=0)
    limit: int = Field(default=30, ge=1, le=100)


class PostTermsQuery(Body):
    kind: TermKind
    q: str | None = Field(default=None, max_length=200, description="Words of the name.")
    chosen: str | None = Field(default=None, description="One that is wanted in any case.")
    limit: int = Field(default=200, ge=1, le=500)


class PostPlaceQuery(Body):
    item: str = Field(description="A post, a page, a comment or a medium.")


class PostItemQuery(PostFilter):
    item: str


class CommentsQuery(Body):
    item: str
    offset: int = Field(default=0, ge=0)
    limit: int = Field(default=50, ge=1, le=100)


class PostsAbout(Document):
    posts: int
    pages: int
    media: int
    comments: int
    first_day: str | None
    last_day: str | None
    terms: dict[TermKind, int] = Field(description="How many of them have posts.")


class PostTerm(Document):
    id: str
    name: str


class PostTermCount(PostTerm):
    depth: int = Field(description="How many categories it is in.")
    posts: int


class PostTerms(Document):
    total: int
    terms: list[PostTermCount] = Field(
        description="All of them in their order, or, when there are more than asked for or words "
        "are given, those with most posts."
    )
    chosen: PostTermCount | None


class PostTitle(Document):
    id: str
    title: str | None


class PostPicture(Document):
    id: str
    url: str = Field(description="Of the saved file, on an origin of its own.")


class PostEntry(Document):
    id: str
    objects: list[ObjectName] = Field(description="The post in all captures.")
    kind: PostKind
    title: str | None
    title_runs: list[FeedRun] = Field(description="The title with the words that were found.")
    url: str | None
    created_at: str | None
    author: PostTerm | None
    categories: list[PostTerm]
    tags: list[PostTerm]
    summary: list[FeedRun]
    picture: PostPicture | None
    comments: int
    protected: bool = Field(description="Behind a password: its text was not given.")
    depth: int = Field(description="Of a page: how many pages it is in.")
    path: list[PostTitle] = Field(description="The pages it is in; in a list, for a search.")


class PostList(Document):
    total: int
    offset: int
    posts: list[PostEntry]


class PostPlace(Document):
    kind: Literal["post", "page", "media"]
    item: str
    comment: int | None = Field(description="The place of a comment among those of the post.")


class PostWebCopy(Document):
    capture: str = Field(description="Of an incremental capture it may be an earlier one.")
    url: str = Field(description="The address of the page in the web copy.")


class PostDetail(PostEntry):
    edited_at: str | None
    nodes: list[FileNode]
    cut: bool = Field(description="Only the beginning of the text is here.")
    away: str | None = Field(description="The capture that has the text, when it is not here.")
    web: PostWebCopy | None = Field(description="Its page as it looked (FR-VIEW-42).")
    inside: list[PostTitle] = Field(description="The pages right inside this one.")
    place: int = Field(description="In the list that the filter leaves.")
    previous: PostTitle | None
    next: PostTitle | None
    entity: dict[str, Any] = Field(description="What else the capture knows of it.")


class Comment(Document):
    id: str
    objects: list[ObjectName] = Field(description="The comment in all captures.")
    author: str | None
    by_owner: bool = Field(description="Of the one whose video it is.")
    pinned: bool
    likes: int | None
    url: str | None
    created_at: str | None
    depth: int
    answers: str | None = Field(description="Who wrote the comment that it answers.")
    nodes: list[FileNode]
    away: str | None = Field(description="The capture that has the text, when it is not here.")


class Comments(Document):
    total: int
    offset: int
    comments: list[Comment]


# --- videos (FR-VIEW-50, ADR-0072) -----------------------------------------------------


VideoSort = Literal["newest", "oldest", "listed", "views"]
VideoRole = Literal["video", "subtitles", "captions", "thumbnail", "other"]
VideoState = Literal["saved", "missing", "away"]


class VideosQuery(Body):
    list: str | None = Field(
        default=None, description="A channel or a playlist to describe, in place of the whole one."
    )


class VideoFilter(Body):
    q: str | None = Field(default=None, max_length=1000, description="As maruvan search has it.")
    list: str | None = Field(
        default=None, description="A channel or a playlist; the lists inside it count too."
    )
    since: str | None = Field(default=None, pattern=DAY)
    until: str | None = Field(default=None, pattern=DAY)
    sort: VideoSort | None = Field(
        default=None,
        description="Without it a playlist has its own order, everything else the newest first.",
    )


class VideoListQuery(VideoFilter):
    offset: int = Field(default=0, ge=0)
    limit: int = Field(default=30, ge=1, le=100)


class VideoListsQuery(Body):
    q: str | None = Field(default=None, max_length=200, description="Words of the title.")
    chosen: str | None = Field(default=None, description="One that is wanted in any case.")
    limit: int = Field(default=200, ge=1, le=500)


class VideoPlaceQuery(Body):
    item: str = Field(description="A video, a comment, a file of a video, or a list.")


class VideoItemQuery(VideoFilter):
    item: str


class VideoSubtitlesQuery(Body):
    item: str = Field(description="The file with the subtitles.")


class VideoSource(Document):
    """A channel or a playlist."""

    id: str
    kind: Literal["channel", "playlist"]
    title: str | None
    objects: list[ObjectName]
    url: str | None
    author: str | None
    nodes: list[FileNode]
    away: str | None = Field(description="The capture that has the text, when it is not here.")
    followers: int | None
    views: int | None
    listed: int | None = Field(description="How many videos the source had in it.")
    videos: int = Field(description="How many of them the capture has.")


class VideosAbout(Document):
    videos: int
    lists: int
    comments: int
    first_day: str | None
    last_day: str | None
    captured_at: str | None
    only: str | None = Field(description="The video, when there is no other.")
    sorts: list[VideoSort]
    sort: VideoSort = Field(description="The usual one of the list.")
    source: VideoSource | None = Field(
        description="The list that was asked for, or the one that has everything in it."
    )


class VideoChoice(Document):
    id: str
    name: str
    depth: int = Field(description="How many lists it is in.")
    videos: int


class VideoLists(Document):
    total: int
    lists: list[VideoChoice]
    chosen: VideoChoice | None


class VideoTitle(Document):
    id: str
    title: str | None


class VideoEntry(Document):
    id: str
    title: str | None
    title_runs: list[FeedRun] = Field(description="The title with the words that were found.")
    objects: list[ObjectName] = Field(description="The video in all captures.")
    url: str | None
    created_at: str | None
    author: str | None
    listed_in: VideoTitle | None
    duration: float | None = Field(description="Seconds.")
    views: int | None
    comments: int = Field(description="In the capture.")
    summary: list[FeedRun] = Field(description="The part that a search found.")
    picture: str | None = Field(description="Of the cover, on an origin of its own.")
    state: VideoState = Field(description="Whether the capture has the video itself.")


class VideoList(Document):
    total: int
    offset: int
    videos: list[VideoEntry]


class VideoPlace(Document):
    kind: Literal["video", "list"]
    item: str
    comment: int | None = Field(description="The place of a comment among those of the video.")


class VideoChapter(Document):
    start: float
    title: str | None


class VideoFile(Document):
    id: str
    role: VideoRole = Field(
        description="subtitles: somebody wrote them; captions: a machine made them."
    )
    name: str
    lang: str | None
    size: int | None
    mime: str | None
    state: VideoState
    away: str | None = Field(description="The capture that has the file, when it is not here.")
    plays: Literal["video", "audio"] | None = Field(
        description="The player that takes it, if its format is one that browsers know."
    )
    words: bool = Field(description="Subtitles that can be read as text.")
    program: bool
    width: int | None
    height: int | None
    url: str | None


class VideoDetail(VideoEntry):
    nodes: list[FileNode]
    cut: bool = Field(description="Only the beginning of the description is here.")
    away: str | None = Field(description="The capture that has the text, when it is not here.")
    likes: int | None
    listed_comments: int | None = Field(description="How many its site said there are.")
    chapters: list[VideoChapter]
    tags: list[str]
    categories: list[str]
    facts: dict[str, str]
    files: list[VideoFile]
    place: int | None = Field(description="In the list that the filter leaves.")
    previous: VideoTitle | None
    next: VideoTitle | None
    entity: dict[str, Any] = Field(description="What else the capture knows of it.")


class VideoCue(Document):
    start: float
    end: float
    text: str


class VideoSubtitles(Document):
    cues: list[VideoCue]
    cut: bool = Field(description="There is more in the file.")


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


# --- the search in all captures (FR-SRCH-02) -------------------------------------------


class SearchQuery(Body):
    q: str = Field(
        max_length=1000,
        description="As maruvan search has it: words, phrases, -without, OR, author:, site:, "
        "type:.",
    )
    collection: str | None = None
    project: str | None = Field(default=None, description="The id of a project.")
    kind: str | None = None
    platform: str | None = None
    type: str | None = Field(default=None, description="A type of files, such as pdf.")
    author: str | None = Field(default=None, description="The whole name.")
    since: str | None = Field(default=None, pattern=DAY)
    until: str | None = Field(default=None, pattern=DAY)
    sort: Literal["relevance", "newest", "oldest"] = "relevance"
    limit: int = Field(default=20, ge=1, le=100)
    cursor: str | None = None


class SearchResult(Document):
    entity_id: str
    capture_id: str = Field(description="The latest capture that has what was found.")
    captures: int = Field(description="In how many captures it was found.")
    collection: str
    project_id: str | None
    project_title: str
    kind: str
    type: str | None = Field(description="What a file is: image, pdf, table and so on.")
    platform: str | None
    title_runs: list[FeedRun]
    runs: list[FeedRun] = Field(description="The text around the words that were found.")
    page: int | None = Field(description="The page of a PDF that this text is on.")
    author: str | None
    created_at: str | None
    url: str | None


class FacetValue(Document):
    value: str = Field(description="What the parameter of the same name takes.")
    title: str | None = Field(default=None, description="The title of a project.")
    count: int


class Facet(Document):
    total: int = Field(description="How many values there are; the list has the first of them.")
    values: list[FacetValue]


class SearchFacets(Document):
    """How many results each value has, with all filters but the one of the facet."""

    collection: Facet
    project: Facet
    kind: Facet
    platform: Facet
    type: Facet
    author: Facet
    year: Facet


class SearchPage(Document):
    total: int
    results: list[SearchResult]
    facets: SearchFacets | None = Field(description="Only with the first page.")
    next_cursor: str | None
    pending: int = Field(description="Captures that the search does not know yet.")
    unread_documents: int = Field(
        description="Saved documents that it knows by name only: their text is not read yet."
    )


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


# --- the space on the disk -------------------------------------------------------------


class UsageRequest(Body):
    again: bool = Field(
        default=False, description="Count also when nothing seems to have changed since."
    )


class UsagePart(Document):
    part: Literal["captures", "trash", "derived", "catalog", "other"] = Field(
        description="derived: the search index and other data that Maruvan can make again."
    )
    bytes: int
    files: int


class UsageKind(Document):
    kind: Literal["web", "video", "audio", "image", "document", "archive", "data", "other"] = Field(
        description="What the files of projects are. web: recorded pages and answers of "
        "servers; data: entities, lists, manifests and logs."
    )
    bytes: int
    files: int


class UsageCollection(Document):
    name: str
    bytes: int
    files: int


class UsageProject(Document):
    project_id: str | None
    listed: bool = Field(description="The catalog has the project, so it has a page.")
    collection: str
    name: str
    title: str
    bytes: int
    files: int
    unfinished: int = Field(description="Bytes of interrupted captures, a part of bytes.")


class UsageDisk(Document):
    free: int
    total: int
    reserve: int = Field(description="Captures pause when less than this is free (FR-JOB-09).")


class Usage(Document):
    """Bytes on the disk. A file that captures share counts once, for the first of them."""

    storage: str
    counted_at: str
    bytes: int
    files: int
    shared: int = Field(description="Bytes that were saved because captures share files.")
    unread: int = Field(description="Files and folders that could not be looked at.")
    disk: UsageDisk
    parts: list[UsagePart]
    kinds: list[UsageKind] = Field(description="Of the part captures.")
    collections: list[UsageCollection] = Field(description="The largest first.")
    projects: list[UsageProject] = Field(description="The largest first.")


class StorageUsage(Document):
    state: Literal["none", "counting", "ready", "failed"]
    files_seen: int = Field(description="Files counted so far.")
    error: Failure | None
    usage: Usage | None = Field(description="The last count, also while a new one runs.")


class ProjectDetail(Project):
    description: str | None
    scope: str | None
    options: dict[str, Any]
    limits: dict[str, Any]
    folder: str
    captures: list[Capture]
    unfinished: UnfinishedCapture | None
    job: Job | None
    dropped: str | None = Field(
        description="The name of the file that was dropped on the page and is imported already, "
        "so the project cannot be saved again. Empty for several files."
    )


class ProjectText(Document):
    """The file of a project as it is now (FR-PRJ-03)."""

    text: str
    sha256: str = Field(description="Of this text. A change names the one it was made from.")
    project: dict[str, Any] | None = Field(
        description="What the file says, as JSON; null when it cannot be read as a project."
    )
    problems: list[Problem] = Field(description="Warnings, and the errors of a broken file.")


class ProjectTextRequest(Body):
    text: str
    sha256: str = Field(description="That of the file which the text was made from.")


class ProjectChange(Body):
    """A JSON Merge Patch (RFC 7396) of the project. Only the lines of what it names change."""

    change: dict[str, Any] = Field(description="null takes a field out.")
    sha256: str = Field(description="That of the file which the change was made from.")


class ProjectRequest(Body):
    detection_id: str
    candidate_id: str
    strategy_id: str
    options: dict[str, Any] = Field(
        default={}, description="With a template and without this field: those of the template."
    )
    template: str | None = Field(
        default=None, description="A name of GET /templates; the project gets its sections."
    )
    name: str | None = None
    title: str | None = None
    description: str | None = None
    collection: str | None = Field(
        default=None, description="Empty: the common one. Without it: that of the template."
    )
    language: Language | None = Field(
        default=None, description="The language of a title and a description that are not given."
    )
    run: bool = Field(default=True, description="Save it now.")
    free_name: bool = Field(
        default=False,
        description="A name that is taken gets a number (-2, -3) and is not refused.",
    )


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
    incremental: bool = Field(
        default=False,
        description="Save only what is new or changed since the last capture, for a strategy with "
        "the capability incremental. Such a capture needs the ones before it (FR-VER-02).",
    )


class Started(Document):
    job: Job
