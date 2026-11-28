"""Errors that map to exit codes (``maruvan_core.exitcodes``)."""

from __future__ import annotations

from typing import ClassVar

from .exitcodes import ExitCode


class MaruvanError(Exception):
    exit_code: ClassVar[ExitCode] = ExitCode.ERROR


class UsageError(MaruvanError):
    exit_code = ExitCode.USAGE


class AccessDenied(MaruvanError):
    exit_code = ExitCode.NEEDS_ACCESS


class ConflictError(MaruvanError):
    exit_code = ExitCode.CONFLICT


class Blocked(MaruvanError):
    exit_code = ExitCode.BLOCKED


class Unavailable(MaruvanError):
    exit_code = ExitCode.UNAVAILABLE
