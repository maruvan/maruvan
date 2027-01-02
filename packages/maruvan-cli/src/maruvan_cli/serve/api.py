"""What the pages of ``maruvan serve`` can ask for, without a word about HTTP (ADR-0010).

Every function takes and gives the models of :mod:`.models`; :mod:`.routes` binds them to
paths. They call the same functions of the core as the commands: a project saved from the
interface is a project file of the storage, and its capture is a ``maruvan run`` of it
(FR-PRJ-07).
"""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from maruvan_core import __version__
from maruvan_core.catalog import (
    Catalog,
    capture_row_of,
    count_unread,
    damaged_captures,
    events_after,
    find_listed,
    list_collections,
    open_job_of,
    page_jobs,
    page_notifications,
    page_projects,
    project_captures,
    read_notifications,
    refresh_project,
    request_cancel,
    request_pause,
    request_resume,
    sync_project,
)
from maruvan_core.catalog.jobs import ACTIVE, STATES, WAITING
from maruvan_core.catalog.schedules import progress_of
from maruvan_core.chain import INCREMENTAL
from maruvan_core.cite import as_bibtex, as_csl, as_text, citation
from maruvan_core.describe import describe
from maruvan_core.detect import PROBE_DEADLINE_S
from maruvan_core.diskspace import configured_reserve, disk_space
from maruvan_core.drafts import Choice, default_name, draft_project
from maruvan_core.dropped import dropped_name, is_used_up
from maruvan_core.errors import ConflictError, MaruvanError, UsageError
from maruvan_core.export import MANIFEST, capture_summary, personal_data_reasons
from maruvan_core.keep import KeepRules, change_keep, plan_captures, stored_keep
from maruvan_core.languages import LANGUAGES, Language, locale_language
from maruvan_core.limits import kind_of, limit_value, raise_limit
from maruvan_core.location import StorageWatch
from maruvan_core.notify import Rules, change_rules, stored_rules
from maruvan_core.package import UNFINISHED
from maruvan_core.plugin_api import Strategy, localized
from maruvan_core.project import ProjectFileError, load_project
from maruvan_core.registry import discover_strategies
from maruvan_core.rename import free_name
from maruvan_core.runner import RunRequest as CaptureRequest
from maruvan_core.runner import run_project
from maruvan_core.scheduler import (
    about,
    change_schedule,
    go_on,
    overview,
    read_schedule,
    resume,
    switch,
)
from maruvan_core.search import entity_summary, entity_twin
from maruvan_core.settings import interface_settings, set_interface_settings
from maruvan_core.storage import DEFAULT_COLLECTION, Storage
from maruvan_core.templates import all_templates, named_template
from maruvan_core.transfer import (
    FileChanged,
    InvalidProject,
    ProjectExists,
    change_stored,
    merge_patch,
    read_stored,
    store_project,
)
from maruvan_core.trash import folder_size, partial_captures, trash_capture
from maruvan_core.viewer import replay_assets

from ..worker import queue_options
from .batches import batch_document
from .blogs import Blogs
from .clips import Clips
from .detections import Detections
from .differences import Differences
from .events import Hub, event_document, job_document
from .failures import ApiError, NotFound, failure_of
from .feeds import Feeds
from .histories import Histories
from .models import (
    AgainRequest,
    Batch,
    BatchRequest,
    CancelRequest,
    CaptureDetail,
    CaptureDiff,
    CaptureState,
    Citation,
    Collections,
    Comments,
    CommentsQuery,
    Detection,
    DetectRequest,
    DiffQuery,
    DiffText,
    DiffTextQuery,
    FeedAbout,
    FeedDays,
    FeedFilter,
    FeedGallery,
    FeedMediaQuery,
    FeedPage,
    FeedPlace,
    FeedPlaceQuery,
    FeedQuery,
    FileContent,
    FileContentQuery,
    FileDetail,
    FileFolders,
    FileFoldersQuery,
    FileItemQuery,
    FileList,
    FileListQuery,
    FilesAbout,
    Import,
    ImportRequest,
    Job,
    JobDetail,
    JobLimit,
    JobQuery,
    Jobs,
    JobsQuery,
    Keep,
    KeepRequest,
    KeptCapture,
    LanguageQuery,
    Marks,
    MarksRequest,
    Notifications,
    NotificationsQuery,
    NotifyRules,
    NotifyRulesRequest,
    ObjectHistory,
    ObjectQuery,
    PackageAbout,
    PackageLog,
    PackageLogQuery,
    PostDetail,
    PostItemQuery,
    PostList,
    PostListQuery,
    PostPlace,
    PostPlaceQuery,
    PostsAbout,
    PostTerms,
    PostTermsQuery,
    Preferences,
    PreferencesRequest,
    Problem,
    ProjectChange,
    ProjectCreated,
    ProjectDetail,
    ProjectRequest,
    Projects,
    ProjectsQuery,
    ProjectText,
    ProjectTextRequest,
    ReadRequest,
    RecordContentQuery,
    RecordDetail,
    RecordList,
    RecordListQuery,
    RecordQuery,
    ResumeRequest,
    RunRequest,
    Schedule,
    ScheduleRequest,
    Schedules,
    SearchPage,
    SearchQuery,
    Session,
    SessionRequest,
    Started,
    StateQuery,
    Status,
    StorageStatus,
    StorageUsage,
    Strategies,
    Templates,
    Timeline,
    UnfinishedCapture,
    Upload,
    Uploads,
    UploadsRequest,
    UsageRequest,
    VideoDetail,
    VideoItemQuery,
    VideoList,
    VideoListQuery,
    VideoLists,
    VideoListsQuery,
    VideoPlace,
    VideoPlaceQuery,
    VideosAbout,
    VideosQuery,
    VideoSubtitles,
    VideoSubtitlesQuery,
    View,
    ViewRequest,
)
from .packages import Packages
from .searches import Searches
from .trees import Trees
from .uploads import Content, Drops
from .usages import Usages
from .views import Views

GROUPS: dict[str, tuple[str, ...]] = {
    "all": (),
    "open": ACTIVE,
    "attention": WAITING,
    "finished": tuple(state for state in STATES if state not in (*ACTIVE, *WAITING)),
}


def capture_folder(catalog: Catalog, root: Path, capture_id: str) -> Path:
    return _find_capture(catalog, root, capture_id)[1]


def _find_capture(catalog: Catalog, root: Path, capture_id: str) -> tuple[dict[str, Any], Path]:
    row = capture_row_of(catalog, capture_id)
    if row is None:
        raise NotFound(f"no capture {capture_id!r}")
    folder = root / row["path"]
    if not (folder / MANIFEST).is_file():
        raise NotFound(f"the folder of capture {capture_id} is gone: {folder}")
    return row, folder


class Api:
    def __init__(
        self,
        catalog: Catalog,
        watch: StorageWatch,
        hub: Hub,
        views: Views,
        feeds: Feeds,
        trees: Trees,
        blogs: Blogs,
        clips: Clips,
        packages: Packages,
        searches: Searches,
        differences: Differences,
        histories: Histories,
        detections: Detections,
        drops: Drops,
        usages: Usages,
        *,
        workers: int,
        worker_running: Callable[[], bool],
        exchange: Callable[[str], str | None],
        reschedule: Callable[[], None],
    ) -> None:
        self.catalog = catalog
        self.watch = watch
        self.root = watch.root
        self.storage = Storage(watch.root)
        self.hub = hub
        self.views = views
        self.feeds = feeds
        self.trees = trees
        self.blogs = blogs
        self.clips = clips
        self.packages = packages
        self.searches = searches
        self.differences = differences
        self.histories = histories
        self.detections = detections
        self.drops = drops
        self.usages = usages
        self.workers = workers
        self.worker_running = worker_running
        self.exchange = exchange
        self.reschedule = reschedule
        """Tells the worker that a schedule was changed."""

    @property
    def language(self) -> Language:
        """What the user chose, else the language of the computer."""
        return self.preferences().language

    def preferences(self) -> Preferences:
        try:
            chosen = interface_settings()
        except UsageError:
            chosen = {}  # a broken settings file: whoever changes a setting is told
        language = chosen.get("language") or locale_language()
        return Preferences.model_validate(
            {"language": language, "theme": chosen.get("theme", "system")}
        )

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
        preferences = self.preferences()
        return Status(
            version=__version__,
            language=preferences.language,
            theme=preferences.theme,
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

    def set_preferences(self, body: PreferencesRequest) -> Preferences:
        """Keep the language and the theme of the interface (FR-UI-06, FR-UI-07). They are in
        the settings file: the address of the interface, and with it what a browser stores for
        it, is another one in every run."""
        set_interface_settings(body.model_dump(exclude_none=True))
        return self.preferences()

    # --- detection and strategies ------------------------------------------------------

    def detect(self, body: DetectRequest) -> Detection:
        """Start to recognize a link. The event ``detect.finished`` tells when it is done."""
        return self.detections.start(
            body.url.strip(),
            language=self.language,
            tls_verify=body.tls_verify,
        )

    def get_detection(self, detection_id: str, query: LanguageQuery) -> Detection:
        """A detection: its state and, when it is done, what can be saved and how."""
        return self.detections.get(detection_id, query.language or self.language)

    def cancel_detection(self, detection_id: str) -> Detection:
        """Stop a detection (FR-UI-02)."""
        return self.detections.cancel(detection_id, self.language)

    def detect_batch(self, body: BatchRequest) -> Batch:
        """Start to recognize a list of links (FR-UI-01). The event ``detect.batch`` tells when
        more of them are done, and when all are."""
        batch = self.detections.start_batch(body.text, tls_verify=body.tls_verify)
        return batch_document(batch, self.catalog, self.language)

    def get_batch(self, batch_id: str, query: LanguageQuery) -> Batch:
        """A list of links: what each is, how the policies would save it, and the project that
        was made from it or that has the same address."""
        batch = self.detections.batch(batch_id)
        return batch_document(batch, self.catalog, query.language or self.language)

    def cancel_batch(self, batch_id: str) -> Batch:
        """Stop to recognize a list of links. Those that are done stay."""
        batch = self.detections.cancel_batch(batch_id)
        return batch_document(batch, self.catalog, self.language)

    def detect_again(self, batch_id: str, body: AgainRequest) -> Batch:
        """Recognize some links of a list once more."""
        batch = self.detections.again(batch_id, body.detection_ids, tls_verify=body.tls_verify)
        return batch_document(batch, self.catalog, self.language)

    # --- files that were dropped on the page -------------------------------------------

    def announce_files(self, body: UploadsRequest) -> Uploads:
        """Name files before they are sent (FR-UI-14): what each of them is for, and whether the
        disk has room for all."""
        return self.drops.announce(body.files)

    def receive_file(self, upload_id: str, body: Content) -> Upload:
        """Send the content of a file. A list of links gives its links and is not kept."""
        return self.drops.receive(upload_id, body)

    def remove_file(self, upload_id: str) -> Upload:
        """Forget a file that was not imported."""
        return self.drops.remove(upload_id)

    def import_files(self, body: ImportRequest) -> Import:
        """Import files that were sent: web archives as new projects, and packages of Maruvan into
        theirs. The event ``import.updated`` tells how it goes."""
        return self.drops.start(body.upload_ids, together=body.together, run=self._run_new)

    def _run_new(self, project_id: str, folder: Path) -> str:
        return self._queue(project_id, folder, fresh=False).job_id

    def get_import(self, import_id: str) -> Import:
        """An import: what became of each file."""
        return self.drops.get(import_id)

    def cancel_import(self, import_id: str) -> Import:
        """Stop an import. What is imported already stays."""
        return self.drops.cancel(import_id)

    # --- strategies and templates ------------------------------------------------------

    def strategies(self) -> Strategies:
        """The installed strategies with the JSON Schemas of their options."""
        found = describe()["strategies"]
        for one in found:  # describe has only the languages that the strategy itself speaks
            for name in ("title", "description"):
                texts = {language: localized(one[name], language) for language in LANGUAGES}
                one[name] = {**one[name], **texts}
        return Strategies.model_validate({"strategies": found})

    def templates(self) -> Templates:
        """The templates for a new project (FR-PRJ-11). One with an error is left out: `maruvan
        templates list` says what is wrong with it."""
        strategies = _strategies()
        found = []
        for template in all_templates(strategies):
            if not template.valid:
                continue
            texts = {
                name: {one: template.text_of(name, one) or template.name for one in LANGUAGES}
                for name in ("title", "description")
                if name == "title" or template.data.get(name)
            }
            project = template.project
            strategy = project.pop("strategy", None) or {}
            found.append(
                {
                    "name": template.name,
                    "title": texts["title"],
                    "description": texts.get("description"),
                    "own": not template.builtin,
                    "types": template.types,
                    "strategy": strategy.get("id"),
                    "options": strategy.get("options") or {},
                    "collection": project.pop("collection", None),
                    "schedule": project.pop("schedule", None),
                    "sections": list(project),
                }
            )
        return Templates.model_validate({"templates": found})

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

    def usage(self) -> StorageUsage:
        """What the storage takes on the disk, as it was counted last (FR-STO-10)."""
        return self.usages.get()

    def count_usage(self, body: UsageRequest) -> StorageUsage:
        """Count what the storage takes on the disk, unless the last count still holds. The event
        ``usage.updated`` tells how far it is and when it is ready."""
        return self.usages.count(again=body.again)

    def project(self, project_id: str) -> ProjectDetail:
        """A project with its captures, the newest first."""
        row, folder = self._project(project_id)
        try:
            data = load_project(folder / "project.yaml").data
        except ProjectFileError:
            data = {}  # edited by hand and broken: its captures are still there
        target, strategy = data.get("target") or {}, data.get("strategy") or {}
        path = str(target.get("path") or "")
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
                "dropped": dropped_name(path) if is_used_up(folder, path) else None,
            }
        )

    def project_text(self, project_id: str) -> ProjectText:
        """The file of a project, with what is wrong in it."""
        _, folder = self._project(project_id)
        return _text_of(folder, _strategies())

    def replace_project(self, project_id: str, body: ProjectTextRequest) -> ProjectText:
        """Write another file of the project. One with an error is not written, and neither is
        one of another project: the id, the name and the collection stay."""
        return self._edited(project_id, lambda _: body.text, body.sha256)

    def change_project(self, project_id: str, body: ProjectChange) -> ProjectText:
        """Change some fields in the file of the project, which keeps its comments and the order
        of its keys (FR-PRJ-03)."""
        return self._edited(project_id, lambda text: merge_patch(text, body.change), body.sha256)

    def _edited(self, project_id: str, edit: Callable[[str], str], sha256: str) -> ProjectText:
        _, folder = self._project(project_id)
        strategies = _strategies()
        before = (read_stored(folder).data or {}).get("schedule")
        try:
            change_stored(folder, edit, strategies=strategies, expected=sha256)
        except FileChanged as exc:
            raise ApiError(409, "file_changed", str(exc)) from None
        refresh_project(self.catalog, self.root, folder)
        now = _text_of(folder, strategies)
        after = (now.project or {}).get("schedule")
        if after != before:  # as with the form of the schedule: what the user sets runs
            if after is None:
                resume(folder)
            else:
                go_on(self.catalog, folder)
            self.reschedule()
            self.hub.emit("schedule.updated", {"project_id": project_id})
        self.hub.emit("project.updated", {"project_id": project_id})
        return now

    def create_project(self, body: ProjectRequest) -> ProjectCreated:
        """Make a project from a detection and save it. The project file is the one that
        ``maruvan project new`` would write."""
        language = body.language or self.language
        detection = self.detections.result(body.detection_id, language)
        candidate = next(
            (c for c in detection["candidates"] if c["candidate_id"] == body.candidate_id), None
        )
        if candidate is None:
            raise UsageError(f"detection {body.detection_id} has no {body.candidate_id!r}")
        if not any(s["strategy_id"] == body.strategy_id for s in candidate["strategies"]):
            raise UsageError(f"strategy {body.strategy_id!r} does not apply to this resource")
        strategies = _strategies()
        template, only_options = None, False
        if body.template is not None:
            template = named_template(body.template, strategies)
            if not template.suits(candidate["resource_type"]) or template.strategy not in (
                None,
                body.strategy_id,
            ):
                raise UsageError(f"the template {template.name} does not suit this resource")
            only_options = "options" in body.model_fields_set  # the form shows those it has
        title = (body.title or "").strip() or None
        name = (body.name or "").strip() or default_name(candidate, title)
        collection = (body.collection or "").strip() or None
        if collection is None and template is not None:
            common = template.project.get("collection")
            if common is not None:
                collection = common if body.collection is None else DEFAULT_COLLECTION
        while True:
            text = draft_project(
                detection,
                Choice(candidate, body.strategy_id),
                name=name,
                title=title,
                description=(body.description or "").strip() or None,
                collection=collection,
                options=body.options or None,
                language=language,
                made_by="maruvan serve",
                template=template,
                only_options=only_options,
            )
            try:
                stored = store_project(self.storage, text, strategies)
                break
            except ConflictError as exc:
                taken = self._exists(exc, collection or DEFAULT_COLLECTION, name)
                if not body.free_name:
                    raise taken from None
                name = taken.details["free_name"]
        registered = stored.registered
        self.detections.saved(body.detection_id, registered.id)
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
        mode = INCREMENTAL if body.incremental else None
        return Started(job=self._queue(project_id, folder, fresh=body.fresh, mode=mode))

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
                "personal_data": personal_data_reasons(folder),
            }
        )

    def view(self, capture_id: str, body: ViewRequest) -> View:
        """Open a capture (FR-VIEW-01, FR-VIEW-06): the address of its page, for an iframe or
        a tab, or the word that the interface shows it itself, as a feed, files, posts or
        videos. With ``item`` it opens at an entity, in a viewer that shows it (FR-SRCH-05). When
        somebody goes to another capture, what was open there opens here too (FR-VIEW-13)."""
        _, folder = self._capture(capture_id)
        item, entity = body.item, None
        if item is not None:
            entity = entity_summary(self.storage, folder, item)
            if entity is None and (twin := entity_twin(self.storage, folder, item)) is not None:
                item, entity = twin
        return self.views.open(
            capture_id,
            folder,
            body.mode,
            body.language or self.language,
            item=item,
            entity=None if item is None else entity or {},
            page=body.page,
        )

    def marks(self, project_id: str, body: MarksRequest) -> Marks:
        """What the captures of a project say of these objects (FR-VIEW-24): changed, gone or
        missing, and since when."""
        return self.histories.marks(self._project(project_id)[1], body)

    def history(self, project_id: str, query: ObjectQuery) -> ObjectHistory:
        """When an object of a project came, changed and went, and its versions (FR-VER-06)."""
        return self.histories.history(self._project(project_id)[1], query)

    def timeline(self, project_id: str) -> Timeline:
        """How many objects a project had at each of its captures, and how many changed
        (FR-DIFF-04)."""
        return self.histories.timeline(self._project(project_id)[1])

    def state(self, capture_id: str, query: StateQuery) -> CaptureState:
        """What a project had at the time of a capture, and what it did not have any more
        (FR-VER-06)."""
        return self.histories.state(self._capture(capture_id)[1], query)

    def diff(self, capture_id: str, other_id: str, query: DiffQuery) -> CaptureDiff:
        """What is new, changed, gone, back or missing between two captures of a project
        (FR-DIFF-01…03), in any order: the one that was made first is ``earlier``. Of pages that
        a browser recorded, both screenshots (FR-DIFF-05)."""
        return self.differences.page(capture_id, other_id, query)

    def diff_text(self, capture_id: str, other_id: str, query: DiffTextQuery) -> DiffText:
        """All places where the text of one object differs between two captures."""
        return self.differences.text(capture_id, other_id, query)

    def search(self, query: SearchQuery) -> SearchPage:
        """Search in all captures of the storage (FR-SRCH-02). The first page has the facets."""
        return self.searches.page(query)

    def feed(self, capture_id: str) -> FeedAbout:
        """The channel of a capture (FR-VIEW-20) and what its feed can be filtered by."""
        return self.feeds.about(capture_id)

    def feed_items(self, capture_id: str, query: FeedQuery) -> FeedPage:
        """Messages of a channel from any place on (FR-VIEW-21), or comments to one."""
        return self.feeds.page(capture_id, query)

    def feed_place(self, capture_id: str, query: FeedPlaceQuery) -> FeedPlace:
        """The place of a message, or of the first one of a day."""
        return self.feeds.place(capture_id, query)

    def feed_days(self, capture_id: str, query: FeedFilter) -> FeedDays:
        """The days with messages and how many each has."""
        return self.feeds.days(capture_id, query)

    def feed_media(self, capture_id: str, query: FeedMediaQuery) -> FeedGallery:
        """Saved media of a channel, the newest first (FR-VIEW-26)."""
        return self.feeds.media(capture_id, query)

    def files(self, capture_id: str) -> FilesAbout:
        """How much a capture of a folder, a storage or a file has."""
        return self.trees.about(capture_id)

    def file_list(self, capture_id: str, query: FileListQuery) -> FileList:
        """A part of a folder, or of what a search by name finds (FR-VIEW-30)."""
        return self.trees.page(capture_id, query)

    def file_folders(self, capture_id: str, query: FileFoldersQuery) -> FileFolders:
        """The folders inside one, for the tree (FR-VIEW-30)."""
        return self.trees.folders(capture_id, query)

    def file_item(self, capture_id: str, query: FileItemQuery) -> FileDetail:
        """Everything that is known of a file or a folder (FR-VIEW-32)."""
        return self.trees.item(capture_id, query)

    def file_content(self, capture_id: str, query: FileContentQuery) -> FileContent:
        """The beginning of a text, a Markdown document or a table (FR-VIEW-31)."""
        return self.trees.content(capture_id, query)

    def package(self, capture_id: str) -> PackageAbout:
        """The files of a package (FR-VIEW-60): how many there are, and those to begin with."""
        return self.packages.about(capture_id)

    def package_list(self, capture_id: str, query: FileListQuery) -> FileList:
        """A part of a folder of the package at any place, or the files whose name has the
        words."""
        return self.packages.page(capture_id, query)

    def package_folders(self, capture_id: str, query: FileFoldersQuery) -> FileFolders:
        """The folders of the package inside one, for the tree."""
        return self.packages.folders(capture_id, query)

    def package_item(self, capture_id: str, query: FileItemQuery) -> FileDetail:
        """A file of the package: its purpose, its checksum in the manifest, and whether the
        file still has it."""
        return self.packages.item(capture_id, query)

    def package_content(self, capture_id: str, query: FileContentQuery) -> FileContent:
        """The beginning of a text of the package, also of a compressed one, as data."""
        return self.packages.content(capture_id, query)

    def package_log(self, capture_id: str, query: PackageLogQuery) -> PackageLog:
        """The events of the job log from any place on."""
        return self.packages.log(capture_id, query)

    def record_list(self, capture_id: str, query: RecordListQuery) -> RecordList:
        """The records of a WARC file from any place on (FR-VIEW-61)."""
        return self.packages.records(capture_id, query)

    def record(self, capture_id: str, query: RecordQuery) -> RecordDetail:
        """A record of a WARC file: its headers, those of HTTP, and what goes with it."""
        return self.packages.record(capture_id, query)

    def record_content(self, capture_id: str, query: RecordContentQuery) -> FileContent:
        """The beginning of the content of a record, as data."""
        return self.packages.record_content(capture_id, query)

    def posts(self, capture_id: str) -> PostsAbout:
        """How much a capture of a site through its CMS has, and what its posts can be filtered
        by. Its media are files: /captures/{capture_id}/files."""
        return self.blogs.about(capture_id)

    def post_terms(self, capture_id: str, query: PostTermsQuery) -> PostTerms:
        """The categories, the tags or the authors that posts can be filtered by."""
        return self.blogs.terms(capture_id, query)

    def post_list(self, capture_id: str, query: PostListQuery) -> PostList:
        """Posts from any place on, or the pages of the site in their order (FR-VIEW-40)."""
        return self.blogs.page(capture_id, query)

    def post_place(self, capture_id: str, query: PostPlaceQuery) -> PostPlace:
        """What shows a post, a comment or a medium."""
        return self.blogs.place(capture_id, query)

    def post_item(self, capture_id: str, query: PostItemQuery) -> PostDetail:
        """A post or a page with its text (FR-VIEW-41)."""
        return self.blogs.item(capture_id, query)

    def post_comments(self, capture_id: str, query: CommentsQuery) -> Comments:
        """The comments of a post, each after the one that it answers."""
        return self.blogs.comments(capture_id, query)

    def videos(self, capture_id: str, query: VideosQuery) -> VideosAbout:
        """How many videos a capture has, and the channel or the playlist that they are in
        (FR-VIEW-50)."""
        return self.clips.about(capture_id, query)

    def video_lists(self, capture_id: str, query: VideoListsQuery) -> VideoLists:
        """The channels and the playlists that videos can be filtered by."""
        return self.clips.lists(capture_id, query)

    def video_list(self, capture_id: str, query: VideoListQuery) -> VideoList:
        """Videos from any place on."""
        return self.clips.page(capture_id, query)

    def video_place(self, capture_id: str, query: VideoPlaceQuery) -> VideoPlace:
        """What shows a video, a comment, a file or a list."""
        return self.clips.place(capture_id, query)

    def video_item(self, capture_id: str, query: VideoItemQuery) -> VideoDetail:
        """A video with its description, its chapters and its files."""
        return self.clips.item(capture_id, query)

    def video_subtitles(self, capture_id: str, query: VideoSubtitlesQuery) -> VideoSubtitles:
        """What is said in a video and when, from one of its files with subtitles."""
        return self.clips.subtitles(capture_id, query)

    def video_comments(self, capture_id: str, query: CommentsQuery) -> Comments:
        """The comments of a video, each after the one that it answers."""
        return self.clips.comments(capture_id, query)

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
            limit=self._limit(row),
            saved_bytes=sum(folder_size(path)[0] for path in self._unfinished(row))
            if query.saved
            else None,
        )

    def pause_job(self, job_id: str) -> Started:
        """Stop a job and keep what was saved, to go on later (FR-JOB-14)."""
        return self._change(job_id, lambda: request_pause(self.catalog, job_id))

    def resume_job(self, job_id: str, body: ResumeRequest) -> Started:
        """Queue a paused job again, or one that stopped at a limit: with ``limit``, the new
        value is written into the project first (FR-JOB-16)."""
        if body.limit is None:
            return self._change(job_id, lambda: request_resume(self.catalog, job_id, self.root))
        row, _ = self._events(job_id, None, 1)
        limit = self._limit(row)
        if limit is None:
            raise ConflictError(f"job {job_id} does not wait at a limit")
        _, folder = self._project(row["project_id"])
        strategies = _strategies()
        strategy = strategies[str(load_project(folder / "project.yaml").data["strategy"]["id"])]
        option, value = limit.option, body.limit
        change_stored(
            folder,
            lambda text: raise_limit(text, strategy.Options, option, value),
            strategies=strategies,
        )
        return self._change(
            job_id,
            lambda: request_resume(self.catalog, job_id, self.root, from_storage=True),
        )

    def cancel_job(self, job_id: str, body: CancelRequest) -> Started:
        """Stop a job for good. With ``discard`` its unfinished capture goes to the trash: the
        run of a running job moves it, and here it is done for a job that nobody runs."""

        def change() -> None:
            row = request_cancel(self.catalog, job_id, discard=body.discard)
            if body.discard and row["state"] == "cancelled":
                for path in self._unfinished(row):
                    trash_capture(self.storage, path)

        return self._change(job_id, change)

    # --- schedules --------------------------------------------------------------------------

    def schedules(self) -> Schedules:
        """The projects that run by themselves (FR-SCH-01)."""
        items = overview(self.catalog, self.root)
        return Schedules(schedules=[Schedule.model_validate(item) for item in items])

    def schedule(self, project_id: str) -> Schedule:
        """When a project runs by itself, if it does."""
        row, folder = self._project(project_id)
        scheduled = read_schedule(folder / "project.yaml")
        if scheduled is not None:
            progress = progress_of(self.catalog).get(project_id)
            return Schedule.model_validate(about(scheduled, progress))
        return Schedule(
            project_id=project_id,
            project=row["name"],
            collection=row["collection"],
            title=row["title"] or row["name"],
            schedule=None,
            paused=False,
            problem=None,
            next_run_at=None,
            last_run_at=None,
            last_job_id=None,
            note=None,
        )

    def set_schedule(self, project_id: str, body: ScheduleRequest) -> Schedule:
        """Write the schedule into the project (FR-PRJ-03); a paused one goes on."""
        _, folder = self._project(project_id)
        change_schedule(folder, body.model_dump(exclude_none=True), _strategies())
        go_on(self.catalog, folder)
        self.hub.emit("project.updated", {"project_id": project_id})
        return self._rescheduled(project_id)

    def remove_schedule(self, project_id: str) -> Schedule:
        """The project runs only on request from now on."""
        _, folder = self._project(project_id)
        change_schedule(folder, None)
        resume(folder)
        self.hub.emit("project.updated", {"project_id": project_id})
        return self._rescheduled(project_id)

    def pause_schedule(self, project_id: str) -> Schedule:
        """Stop the schedule for a time; a run in the queue stays there."""
        return self._switch(project_id, paused=True)

    def resume_schedule(self, project_id: str) -> Schedule:
        """Let a paused schedule go on, an interval after the last capture."""
        return self._switch(project_id, paused=False)

    def _switch(self, project_id: str, *, paused: bool) -> Schedule:
        _, folder = self._project(project_id)
        switch(self.catalog, folder, paused=paused)
        return self._rescheduled(project_id)

    def _rescheduled(self, project_id: str) -> Schedule:
        self.reschedule()
        self.hub.emit("schedule.updated", {"project_id": project_id})
        return self.schedule(project_id)

    # --- notifications ----------------------------------------------------------------------

    def notifications(self, query: NotificationsQuery) -> Notifications:
        """What happened while nobody looked (FR-SCH-04)."""
        items, after, unread = page_notifications(
            self.catalog,
            unread=query.unread,
            every=query.every,
            project_id=query.project_id,
            limit=query.limit,
            cursor=query.cursor,
        )
        return Notifications.model_validate(
            {"notifications": items, "unread": unread, "next_cursor": after}
        )

    def read_notifications(self, body: ReadRequest) -> Notifications:
        """Mark notifications as read; the answer has no list, only how many are not read."""
        read_notifications(self.catalog, body.ids)
        self.hub.look()
        return Notifications(notifications=[], unread=count_unread(self.catalog), next_cursor=None)

    def notify_rules(self, project_id: str) -> NotifyRules:
        """What a project tells."""
        rules, own = stored_rules(self._project(project_id)[1])
        return NotifyRules(**rules.to_dict(), own=own)

    def set_notify_rules(self, project_id: str, body: NotifyRulesRequest) -> NotifyRules:
        """Write the rules into the project (FR-PRJ-03)."""
        return self._ruled(project_id, Rules(**body.model_dump()))

    def remove_notify_rules(self, project_id: str) -> NotifyRules:
        """The project tells of everything when it has a schedule, else of nothing."""
        return self._ruled(project_id, None)

    def _ruled(self, project_id: str, rules: Rules | None) -> NotifyRules:
        _, folder = self._project(project_id)
        change_rules(folder, rules, _strategies())
        self.hub.emit("project.updated", {"project_id": project_id})  # its file is another one
        return self.notify_rules(project_id)

    def keep(self, project_id: str) -> Keep:
        """Which captures of a project stay, and why."""
        _, folder = self._project(project_id)
        rules = stored_keep(folder)
        if rules is None:
            no_rules = KeepRules().to_dict()
            return Keep(**no_rules, own=False, captures=[], bytes=0, blocked=None)
        plan = plan_captures(self.catalog, self.storage, folder, rules)
        going = {one.capture_id for one in plan.goes}
        rows = project_captures(self.catalog, project_id)
        return Keep(
            **rules.to_dict(),
            own=True,
            captures=[
                KeptCapture(
                    capture_id=one.capture_id,
                    goes=one.capture_id in going,
                    reasons=list(one.reasons),
                    objects=one.objects,
                )
                for one in plan.captures
            ],
            bytes=sum(row["bytes"] or 0 for row in rows if row["capture_id"] in going),
            blocked=plan.blocked,
        )

    def set_keep(self, project_id: str, body: KeepRequest) -> Keep:
        """Write the rules into the project (FR-PRJ-03). Nothing goes before the next capture."""
        rules = KeepRules(**body.model_dump())
        if not rules.counts():
            raise UsageError("the rules name no capture to keep")
        return self._kept(project_id, rules)

    def remove_keep(self, project_id: str) -> Keep:
        """All captures of the project stay."""
        return self._kept(project_id, None)

    def _kept(self, project_id: str, rules: KeepRules | None) -> Keep:
        _, folder = self._project(project_id)
        change_keep(folder, rules, _strategies())
        self.hub.emit("project.updated", {"project_id": project_id})
        return self.keep(project_id)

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

    def _unfinished(self, row: dict[str, Any]) -> list[Path]:
        """The interrupted captures that the project of a job keeps for a resume."""
        if row["kind"] != "capture" or not row.get("project"):
            return []
        return partial_captures(
            self.storage.project_dir(row["collection"] or DEFAULT_COLLECTION, row["project"])
        )

    def _limit(self, row: dict[str, Any]) -> JobLimit | None:
        """The limit a waiting job stopped at, with its value in the project now."""
        if row["state"] != "awaiting_input" or not row["capture_id"] or not row["project_id"]:
            return None
        capture = capture_row_of(self.catalog, row["capture_id"])
        option = str((capture or {}).get("coverage", {}).get("stopped_by"))
        kind = kind_of(option)
        if kind is None:
            return None
        try:
            _, folder = self._project(row["project_id"])
            data = load_project(folder / "project.yaml").data
            strategies = _strategies()
            value = limit_value(strategies[data["strategy"]["id"]].Options, data, option)
        except (KeyError, ValueError, MaruvanError, ProjectFileError):
            return None  # the project was changed by hand and cannot be read, or is gone
        return JobLimit(option=option, kind=kind, value=value)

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
        return _find_capture(self.catalog, self.root, capture_id)

    def _queue(self, project_id: str, folder: Path, *, fresh: bool, mode: str | None = None) -> Job:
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
                path=path, storage_root=self.root, queue=queue_options(path, fresh=fresh, mode=mode)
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
        free = free_name(self.storage, collection, name)
        return ApiError(409, "project_exists", str(exc), free_name=free, **details)


def _strategies() -> dict[str, type[Strategy]]:
    return {entry.strategy.id: entry.strategy for entry in discover_strategies()}


def _text_of(folder: Path, strategies: Mapping[str, type[Strategy]]) -> ProjectText:
    stored = read_stored(folder, strategies)
    return ProjectText(
        text=stored.text,
        sha256=stored.sha256,
        project=stored.data,
        problems=[Problem(**one.to_dict()) for one in stored.problems],
    )


def _unfinished(project_dir: Path) -> UnfinishedCapture | None:
    """The newest capture that a run left unfinished and that the next run goes on with."""
    folders = sorted((project_dir / "captures").glob(f"*{UNFINISHED[0]}"))
    if not folders:
        return None
    return UnfinishedCapture.model_validate(capture_summary(folders[-1]))
