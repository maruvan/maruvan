"""The paths of the API of ``maruvan serve`` and their OpenAPI 3.1 description (spec 15.1).

The table below is the only place where a path is named: the server answers from it, and the
description, from which the client of the pages is generated (ADR-0004), is made from it.
"""

from __future__ import annotations

import inspect
import re
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any
from urllib.parse import unquote

from pydantic import BaseModel
from pydantic.json_schema import models_json_schema

from maruvan_core import __version__

from .api import Api
from .events import EVENTS
from .failures import ApiError
from .models import (
    AgainRequest,
    Batch,
    BatchRequest,
    CancelRequest,
    CaptureDetail,
    CaptureDiff,
    CaptureState,
    Collections,
    Comments,
    CommentsQuery,
    Detection,
    DetectRequest,
    DiffQuery,
    DiffText,
    DiffTextQuery,
    ErrorDocument,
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
    JobDetail,
    JobQuery,
    Jobs,
    JobsQuery,
    Keep,
    KeepRequest,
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
    StorageUsage,
    Strategies,
    Templates,
    Timeline,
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

PREFIX = "/api/v1"
EVENTS_PATH = f"{PREFIX}/events"
OPENAPI_PATH = f"{PREFIX}/openapi.json"
_PARAMETER = re.compile(r"\{(\w+)\}")


@dataclass(frozen=True)
class Route:
    method: str
    path: str
    call: Callable[..., BaseModel]
    answer: type[BaseModel]
    body: type[BaseModel] | None = None
    query: type[BaseModel] | None = None
    status: int = 200
    token: bool = True
    """False: the request that gets the token."""
    storage: bool = True
    """False: works while the disk of the storage is away."""
    file: bool = False
    """The body is a file of any size. ``call`` reads it as it comes."""

    def match(self, path: str) -> dict[str, str] | None:
        pattern = _PARAMETER.sub(r"(?P<\1>[^/]+)", self.path)
        found = re.fullmatch(pattern, path)
        return None if found is None else {k: unquote(v) for k, v in found.groupdict().items()}


ROUTES = (
    Route("POST", "/session", Api.session, Session, SessionRequest, token=False, storage=False),
    Route("GET", "/status", Api.status, Status, storage=False),
    Route(
        "POST", "/preferences", Api.set_preferences, Preferences, PreferencesRequest, storage=False
    ),
    Route("POST", "/detect", Api.detect, Detection, DetectRequest, status=202, storage=False),
    Route(
        "GET",
        "/detect/{detection_id}",
        Api.get_detection,
        Detection,
        query=LanguageQuery,
        storage=False,
    ),
    Route("DELETE", "/detect/{detection_id}", Api.cancel_detection, Detection, storage=False),
    Route("POST", "/batches", Api.detect_batch, Batch, BatchRequest, status=202),
    Route("GET", "/batches/{batch_id}", Api.get_batch, Batch, query=LanguageQuery),
    Route("DELETE", "/batches/{batch_id}", Api.cancel_batch, Batch),
    Route("POST", "/batches/{batch_id}/again", Api.detect_again, Batch, AgainRequest, status=202),
    Route("POST", "/uploads", Api.announce_files, Uploads, UploadsRequest, status=201),
    Route("PUT", "/uploads/{upload_id}", Api.receive_file, Upload, file=True),
    Route("DELETE", "/uploads/{upload_id}", Api.remove_file, Upload),
    Route("POST", "/imports", Api.import_files, Import, ImportRequest, status=202),
    Route("GET", "/imports/{import_id}", Api.get_import, Import),
    Route("DELETE", "/imports/{import_id}", Api.cancel_import, Import),
    Route("GET", "/strategies", Api.strategies, Strategies, storage=False),
    Route("GET", "/templates", Api.templates, Templates, storage=False),
    Route("GET", "/collections", Api.collections, Collections),
    Route("GET", "/storage/usage", Api.usage, StorageUsage),
    Route("POST", "/storage/usage", Api.count_usage, StorageUsage, UsageRequest, status=202),
    Route("GET", "/search", Api.search, SearchPage, query=SearchQuery),
    Route("GET", "/projects", Api.projects, Projects, query=ProjectsQuery),
    Route("POST", "/projects", Api.create_project, ProjectCreated, ProjectRequest, status=201),
    Route("GET", "/projects/{project_id}", Api.project, ProjectDetail),
    Route("POST", "/projects/{project_id}/run", Api.run_project, Started, RunRequest, status=202),
    Route("POST", "/projects/{project_id}/marks", Api.marks, Marks, MarksRequest),
    Route("GET", "/projects/{project_id}/history", Api.history, ObjectHistory, query=ObjectQuery),
    Route("GET", "/projects/{project_id}/timeline", Api.timeline, Timeline),
    Route("PATCH", "/projects/{project_id}", Api.change_project, ProjectText, body=ProjectChange),
    Route("GET", "/projects/{project_id}/yaml", Api.project_text, ProjectText),
    Route(
        "PUT",
        "/projects/{project_id}/yaml",
        Api.replace_project,
        ProjectText,
        body=ProjectTextRequest,
    ),
    Route("GET", "/projects/{project_id}/notify", Api.notify_rules, NotifyRules),
    Route(
        "PUT",
        "/projects/{project_id}/notify",
        Api.set_notify_rules,
        NotifyRules,
        NotifyRulesRequest,
    ),
    Route("DELETE", "/projects/{project_id}/notify", Api.remove_notify_rules, NotifyRules),
    Route("GET", "/projects/{project_id}/keep", Api.keep, Keep),
    Route("PUT", "/projects/{project_id}/keep", Api.set_keep, Keep, KeepRequest),
    Route("DELETE", "/projects/{project_id}/keep", Api.remove_keep, Keep),
    Route("GET", "/captures/{capture_id}", Api.capture, CaptureDetail),
    Route("POST", "/captures/{capture_id}/view", Api.view, View, ViewRequest),
    Route("GET", "/captures/{capture_id}/state", Api.state, CaptureState, query=StateQuery),
    Route("GET", "/captures/{capture_id}/diff/{other_id}", Api.diff, CaptureDiff, query=DiffQuery),
    Route(
        "GET",
        "/captures/{capture_id}/diff/{other_id}/text",
        Api.diff_text,
        DiffText,
        query=DiffTextQuery,
    ),
    Route("GET", "/captures/{capture_id}/feed", Api.feed, FeedAbout),
    Route("GET", "/captures/{capture_id}/feed/items", Api.feed_items, FeedPage, query=FeedQuery),
    Route(
        "GET", "/captures/{capture_id}/feed/place", Api.feed_place, FeedPlace, query=FeedPlaceQuery
    ),
    Route("GET", "/captures/{capture_id}/feed/days", Api.feed_days, FeedDays, query=FeedFilter),
    Route(
        "GET",
        "/captures/{capture_id}/feed/media",
        Api.feed_media,
        FeedGallery,
        query=FeedMediaQuery,
    ),
    Route("GET", "/captures/{capture_id}/files", Api.files, FilesAbout),
    Route("GET", "/captures/{capture_id}/files/list", Api.file_list, FileList, query=FileListQuery),
    Route(
        "GET",
        "/captures/{capture_id}/files/folders",
        Api.file_folders,
        FileFolders,
        query=FileFoldersQuery,
    ),
    Route(
        "GET", "/captures/{capture_id}/files/item", Api.file_item, FileDetail, query=FileItemQuery
    ),
    Route(
        "GET",
        "/captures/{capture_id}/files/content",
        Api.file_content,
        FileContent,
        query=FileContentQuery,
    ),
    Route("GET", "/captures/{capture_id}/package", Api.package, PackageAbout),
    Route(
        "GET",
        "/captures/{capture_id}/package/list",
        Api.package_list,
        FileList,
        query=FileListQuery,
    ),
    Route(
        "GET",
        "/captures/{capture_id}/package/folders",
        Api.package_folders,
        FileFolders,
        query=FileFoldersQuery,
    ),
    Route(
        "GET",
        "/captures/{capture_id}/package/item",
        Api.package_item,
        FileDetail,
        query=FileItemQuery,
    ),
    Route(
        "GET",
        "/captures/{capture_id}/package/content",
        Api.package_content,
        FileContent,
        query=FileContentQuery,
    ),
    Route(
        "GET",
        "/captures/{capture_id}/package/log",
        Api.package_log,
        PackageLog,
        query=PackageLogQuery,
    ),
    Route(
        "GET",
        "/captures/{capture_id}/package/records",
        Api.record_list,
        RecordList,
        query=RecordListQuery,
    ),
    Route(
        "GET", "/captures/{capture_id}/package/record", Api.record, RecordDetail, query=RecordQuery
    ),
    Route(
        "GET",
        "/captures/{capture_id}/package/record/content",
        Api.record_content,
        FileContent,
        query=RecordContentQuery,
    ),
    Route("GET", "/captures/{capture_id}/posts", Api.posts, PostsAbout),
    Route("GET", "/captures/{capture_id}/posts/list", Api.post_list, PostList, query=PostListQuery),
    Route(
        "GET", "/captures/{capture_id}/posts/terms", Api.post_terms, PostTerms, query=PostTermsQuery
    ),
    Route(
        "GET", "/captures/{capture_id}/posts/place", Api.post_place, PostPlace, query=PostPlaceQuery
    ),
    Route(
        "GET", "/captures/{capture_id}/posts/item", Api.post_item, PostDetail, query=PostItemQuery
    ),
    Route(
        "GET",
        "/captures/{capture_id}/posts/comments",
        Api.post_comments,
        Comments,
        query=CommentsQuery,
    ),
    Route("GET", "/captures/{capture_id}/videos", Api.videos, VideosAbout, query=VideosQuery),
    Route(
        "GET",
        "/captures/{capture_id}/videos/lists",
        Api.video_lists,
        VideoLists,
        query=VideoListsQuery,
    ),
    Route(
        "GET", "/captures/{capture_id}/videos/list", Api.video_list, VideoList, query=VideoListQuery
    ),
    Route(
        "GET",
        "/captures/{capture_id}/videos/place",
        Api.video_place,
        VideoPlace,
        query=VideoPlaceQuery,
    ),
    Route(
        "GET",
        "/captures/{capture_id}/videos/item",
        Api.video_item,
        VideoDetail,
        query=VideoItemQuery,
    ),
    Route(
        "GET",
        "/captures/{capture_id}/videos/subtitles",
        Api.video_subtitles,
        VideoSubtitles,
        query=VideoSubtitlesQuery,
    ),
    Route(
        "GET",
        "/captures/{capture_id}/videos/comments",
        Api.video_comments,
        Comments,
        query=CommentsQuery,
    ),
    Route("GET", "/jobs", Api.jobs, Jobs, query=JobsQuery),
    Route("GET", "/jobs/{job_id}", Api.job, JobDetail, query=JobQuery),
    Route("POST", "/jobs/{job_id}/pause", Api.pause_job, Started),
    Route("POST", "/jobs/{job_id}/resume", Api.resume_job, Started, ResumeRequest),
    Route("POST", "/jobs/{job_id}/cancel", Api.cancel_job, Started, CancelRequest),
    Route("GET", "/notifications", Api.notifications, Notifications, query=NotificationsQuery),
    Route("POST", "/notifications/read", Api.read_notifications, Notifications, ReadRequest),
    Route("GET", "/schedules", Api.schedules, Schedules),
    Route("GET", "/schedules/{project_id}", Api.schedule, Schedule),
    Route("PUT", "/schedules/{project_id}", Api.set_schedule, Schedule, ScheduleRequest),
    Route("DELETE", "/schedules/{project_id}", Api.remove_schedule, Schedule),
    Route("POST", "/schedules/{project_id}/pause", Api.pause_schedule, Schedule),
    Route("POST", "/schedules/{project_id}/resume", Api.resume_schedule, Schedule),
)


def find(method: str, path: str) -> tuple[Route, dict[str, str]]:
    """The route of a request and the parameters in its path (without the prefix)."""
    allowed = []
    for route in ROUTES:
        parameters = route.match(path)
        if parameters is None:
            continue
        if route.method == method:
            return route, parameters
        allowed.append(route.method)
    if allowed:
        raise ApiError(405, "invalid_request", f"{path} takes {', '.join(allowed)}")
    raise ApiError(404, "not_found", f"no such path: {PREFIX}{path}")


def takes_file(method: str, path: str) -> bool:
    """Whether the body of a request to this path is a file, with any size."""
    path = path.removeprefix(PREFIX)
    return any(one.file and one.method == method and one.match(path) is not None for one in ROUTES)


def openapi() -> dict[str, Any]:
    """The description of the API, OpenAPI 3.1."""
    taken = {model for route in ROUTES for model in (route.body, route.query) if model}
    given = {route.answer for route in ROUTES} | {ErrorDocument}
    names, schemas = models_json_schema(
        [
            *((model, "validation") for model in sorted(taken, key=lambda m: m.__name__)),
            *((model, "serialization") for model in sorted(given, key=lambda m: m.__name__)),
        ],
        ref_template="#/components/schemas/{model}",
    )
    errors = {
        "description": "An error: what went wrong and what to do.",
        "content": _json(names[(ErrorDocument, "serialization")]),
    }
    paths: dict[str, dict[str, Any]] = {}
    for route in ROUTES:
        parameters = [
            {"name": name, "in": "path", "required": True, "schema": {"type": "string"}}
            for name in _PARAMETER.findall(route.path)
        ]
        if route.query is not None:
            fields = schemas["$defs"][route.query.__name__]["properties"]
            parameters += [{"name": k, "in": "query", "schema": v} for k, v in fields.items()]
        operation: dict[str, Any] = {
            "operationId": route.call.__name__,
            "summary": _summary(route.call),
            "responses": {
                str(route.status): {
                    "description": "OK",
                    "content": _json(names[(route.answer, "serialization")]),
                },
                "default": errors,
            },
        }
        if parameters:
            operation["parameters"] = parameters
        if route.body is not None:
            required = any(field.is_required() for field in route.body.model_fields.values())
            operation["requestBody"] = {
                "required": required,
                "content": _json(names[(route.body, "validation")]),
            }
        if route.file:
            schema = {"type": "string", "format": "binary"}
            operation["requestBody"] = {
                "required": True,
                "content": {"application/octet-stream": {"schema": schema}},
            }
        if not route.token:
            operation["security"] = []
        paths.setdefault(route.path, {})[route.method.lower()] = operation
    paths["/events"] = {
        "get": {
            "operationId": "events",
            "summary": "What happens, as Server-Sent Events. "
            + " ".join(f"{name}: {what}" for name, what in EVENTS.items()),
            "responses": {
                "200": {
                    "description": "OK",
                    "content": {"text/event-stream": {"schema": {"type": "string"}}},
                },
                "default": errors,
            },
        }
    }
    components = schemas["$defs"]
    for model in taken:
        if any(route.query is model for route in ROUTES):
            components.pop(model.__name__)  # written out as parameters
    return {
        "openapi": "3.1.0",
        "info": {
            "title": "Maruvan",
            "version": __version__,
            "description": "The API of the pages of maruvan serve. It is internal and changes "
            "without notice until Maruvan 1.0.",
        },
        "servers": [{"url": PREFIX}],
        "security": [{"token": []}],
        "paths": paths,
        "components": {
            "schemas": components,
            "securitySchemes": {"token": {"type": "http", "scheme": "bearer"}},
        },
    }


def _json(schema: dict[str, Any]) -> dict[str, Any]:
    return {"application/json": {"schema": schema}}


def _summary(call: Callable[..., Any]) -> str:
    return " ".join((inspect.getdoc(call) or "").split())
