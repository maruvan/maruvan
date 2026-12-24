"""The posts and pages of a site from its CMS, which the pages show themselves (FR-VIEW-40,
FR-VIEW-41, ADR-0043). Its media library is a list of files (:mod:`.trees`).

The text of a post goes to the pages as data; its pictures come from the server that has only
files (:mod:`.opened`).
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

from maruvan_core.posts import PostFilters, Posts, is_posts
from maruvan_core.storage import Storage

from .failures import NotFound
from .models import (
    PostComments,
    PostCommentsQuery,
    PostDetail,
    PostFilter,
    PostItemQuery,
    PostList,
    PostListQuery,
    PostPlace,
    PostPlaceQuery,
    PostsAbout,
    PostTerms,
    PostTermsQuery,
)
from .opened import FilesServer, Opened, add_addresses


class Blogs(Opened[Posts]):
    def __init__(self, storage: Storage, locate: Callable[[str], Path], files: FilesServer) -> None:
        super().__init__(
            storage, locate, files, kind=Posts, fits=is_posts, what="a site through its CMS"
        )
        files.contents["media"] = lambda capture_id, entity_id, _: self.use(
            capture_id, lambda posts: posts.file(entity_id)
        )

    def about(self, capture_id: str) -> PostsAbout:
        return PostsAbout.model_validate(self.use(capture_id, Posts.about))

    def terms(self, capture_id: str, query: PostTermsQuery) -> PostTerms:
        return PostTerms.model_validate(
            self.use(
                capture_id,
                lambda posts: posts.terms(
                    query.kind, query=query.q, chosen=query.chosen, limit=query.limit
                ),
            )
        )

    def page(self, capture_id: str, query: PostListQuery) -> PostList:
        found = self.use(
            capture_id,
            lambda posts: posts.page(
                query.kind,
                filters=_filters(query),
                oldest=query.oldest,
                offset=query.offset,
                limit=query.limit,
            ),
        )
        for post in found["posts"]:
            self._add_picture(capture_id, post)
        return PostList.model_validate(found)

    def place(self, capture_id: str, query: PostPlaceQuery) -> PostPlace:
        found = self.use(capture_id, lambda posts: posts.place(query.item))
        if found is None:
            raise NotFound("the capture has no such post, comment or file")
        return PostPlace.model_validate(found)

    def item(self, capture_id: str, query: PostItemQuery) -> PostDetail:
        found = self.use(
            capture_id,
            lambda posts: posts.item(query.item, filters=_filters(query), oldest=query.oldest),
        )
        if found is None:
            raise NotFound("the capture has no such post")
        self._add_picture(capture_id, found)
        self._add_addresses(capture_id, found)
        return PostDetail.model_validate(found)

    def comments(self, capture_id: str, query: PostCommentsQuery) -> PostComments:
        found = self.use(
            capture_id,
            lambda posts: posts.comments(query.item, offset=query.offset, limit=query.limit),
        )
        for comment in found["comments"]:
            self._add_addresses(capture_id, comment)
        return PostComments.model_validate(found)

    def _add_picture(self, capture_id: str, post: dict[str, Any]) -> None:
        if post["picture"] is not None:
            medium = post["picture"]
            post["picture"] = {"id": medium, "url": self._file(capture_id, medium)}

    def _add_addresses(self, capture_id: str, text: dict[str, Any]) -> None:
        add_addresses(text["nodes"], lambda medium: self._file(capture_id, medium))

    def _file(self, capture_id: str, entity_id: str) -> str:
        return self.files.address(capture_id, "media", entity_id, "file")


def _filters(query: PostFilter) -> PostFilters:
    return PostFilters(
        query=(query.q or "").strip() or None,
        category=query.category,
        tag=query.tag,
        author=query.author,
        since=query.since,
        until=query.until,
    )


__all__ = ["Blogs"]
