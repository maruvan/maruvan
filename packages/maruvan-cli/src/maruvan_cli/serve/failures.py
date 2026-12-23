"""Errors as the API of ``maruvan serve`` gives them: an HTTP status and a code that the pages
translate, with the reason and what to do in the message (FR-UI-10)."""

from __future__ import annotations

import logging
from typing import Any

from pydantic import ValidationError

from maruvan_core.errors import MaruvanError, UsageError
from maruvan_core.transfer import InvalidProject

from ..logfile import log_path
from .models import ErrorDocument, Failure, Problem

log = logging.getLogger(__name__)

STATUS = {
    "usage": 400,
    "access": 422,
    "invalid": 422,
    "conflict": 409,
    "blocked": 502,
    "quota": 502,
    "network": 502,
    "unreachable": 502,
    "unavailable": 502,
    "storage": 503,
}
"""The status of an error of the core by its ``error_class``; any other is 500."""


class ApiError(Exception):
    """An error of the API itself."""

    def __init__(self, status: int, code: str, message: str, **details: Any) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.details = details


class NotFound(UsageError):
    """There is no such project, capture, job or detection."""


def failure_of(exc: BaseException) -> tuple[int, Failure]:
    """The HTTP status and the document of an error."""
    if isinstance(exc, ApiError):
        return exc.status, Failure(code=exc.code, message=str(exc), details=exc.details)
    if isinstance(exc, ValidationError):
        problems = [
            Problem(path=".".join(str(part) for part in item["loc"]), message=item["msg"])
            for item in exc.errors(include_url=False, include_context=False, include_input=False)
        ]
        return 422, Failure(
            code="invalid_request", message="the request is not valid", problems=problems
        )
    if isinstance(exc, NotFound):
        return 404, Failure(code="not_found", message=str(exc), exit_code=int(exc.exit_code))
    if isinstance(exc, MaruvanError):
        problems = []
        if isinstance(exc, InvalidProject):
            problems = [Problem(**item.to_dict()) for item in exc.problems]
        return STATUS.get(exc.error_class, 500), Failure(
            code=exc.error_class,
            message=str(exc),
            exit_code=int(exc.exit_code),
            problems=problems,
        )
    log.error("unexpected error", exc_info=exc)
    where = f"; the log has the details: {log_path()}" if log_path().is_file() else ""
    return 500, Failure(code="error", message=f"unexpected error: {type(exc).__name__}{where}")


def error_document(failure: Failure) -> str:
    return ErrorDocument(error=failure).model_dump_json()
