"""The videos of a channel, a playlist or a page, which the pages show themselves (FR-VIEW-50,
ADR-0072).

The descriptions, the comments and the words of the subtitles go to the pages as data; the videos
and their covers come from the server that has only files (:mod:`.opened`).
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

from maruvan_core.storage import Storage
from maruvan_core.videos import VideoFilters, Videos, is_videos

from .failures import NotFound
from .models import (
    Comments,
    CommentsQuery,
    VideoDetail,
    VideoFilter,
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
)
from .opened import FilesServer, Opened


class Clips(Opened[Videos]):
    def __init__(self, storage: Storage, locate: Callable[[str], Path], files: FilesServer) -> None:
        super().__init__(storage, locate, files, kind=Videos, fits=is_videos, what="videos")
        files.contents["video"] = lambda capture_id, entity_id, _: self.use(
            capture_id, lambda videos: videos.file(entity_id)
        )

    def about(self, capture_id: str, query: VideosQuery) -> VideosAbout:
        found = self.use(capture_id, lambda videos: videos.about(query.list))
        if found is None:
            raise NotFound("the capture has no such channel or playlist")
        return VideosAbout.model_validate(found)

    def lists(self, capture_id: str, query: VideoListsQuery) -> VideoLists:
        return VideoLists.model_validate(
            self.use(
                capture_id,
                lambda videos: videos.lists(query=query.q, chosen=query.chosen, limit=query.limit),
            )
        )

    def page(self, capture_id: str, query: VideoListQuery) -> VideoList:
        found = self.use(
            capture_id,
            lambda videos: videos.page(
                filters=_filters(query), sort=query.sort, offset=query.offset, limit=query.limit
            ),
        )
        for video in found["videos"]:
            self._add_picture(capture_id, video)
        return VideoList.model_validate(found)

    def place(self, capture_id: str, query: VideoPlaceQuery) -> VideoPlace:
        found = self.use(capture_id, lambda videos: videos.place(query.item))
        if found is None:
            raise NotFound("the capture has no such video, comment, file or list")
        return VideoPlace.model_validate(found)

    def item(self, capture_id: str, query: VideoItemQuery) -> VideoDetail:
        found = self.use(
            capture_id,
            lambda videos: videos.item(query.item, filters=_filters(query), sort=query.sort),
        )
        if found is None:
            raise NotFound("the capture has no such video")
        self._add_picture(capture_id, found)
        for file in found["files"]:
            saved = file["state"] == "saved"
            file["url"] = self._file(capture_id, file["id"]) if saved else None
        return VideoDetail.model_validate(found)

    def subtitles(self, capture_id: str, query: VideoSubtitlesQuery) -> VideoSubtitles:
        found = self.use(capture_id, lambda videos: videos.subtitles(query.item))
        if found is None:
            raise NotFound("the capture has no such subtitles, or not in a form that is known")
        return VideoSubtitles.model_validate(found)

    def comments(self, capture_id: str, query: CommentsQuery) -> Comments:
        return Comments.model_validate(
            self.use(
                capture_id,
                lambda videos: videos.comments(query.item, offset=query.offset, limit=query.limit),
            )
        )

    def _add_picture(self, capture_id: str, video: dict[str, Any]) -> None:
        if video["picture"] is not None:
            video["picture"] = self._file(capture_id, video["picture"])

    def _file(self, capture_id: str, entity_id: str) -> str:
        return self.files.address(capture_id, "video", entity_id, "file")


def _filters(query: VideoFilter) -> VideoFilters:
    return VideoFilters(
        query=(query.q or "").strip() or None,
        list=query.list,
        since=query.since,
        until=query.until,
    )


__all__ = ["Clips"]
