"""Where the content of a downloaded file goes: ``files/``, WARC or both (FR-REC-04)."""

from __future__ import annotations

from typing import Literal

from maruvan_core.package import PackageWriter

PayloadPolicy = Literal["auto", "files-only", "warc-only", "both"]


def choose_policy(
    package: PackageWriter, policy: PayloadPolicy, threshold: int, size: int, sha256: str
) -> PayloadPolicy:
    """What ``auto`` is for one file: both for a file up to ``threshold`` bytes, only
    ``files/`` for a larger one, and for a file that an earlier capture of the project has too:
    in ``files/`` it takes no new space, in WARC it would (FR-STO-07)."""
    if policy != "auto":
        return policy
    if size > threshold or package.in_earlier(sha256, size):
        return "files-only"
    return "both"
