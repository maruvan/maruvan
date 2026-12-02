"""Credentials referenced by projects and kept on this machine (FR-AUTH-01, FR-AUTH-05).

A project lists references such as ``browser_profile:work`` in ``credentials``; secrets stay
outside project files, packages, logs and WARC (FR-AUTH-04). A browser profile is a folder
that only the OS user can open (mode 0700): the user logs in there with
``maruvan auth login browser`` and Maruvan never sees the password (ADR-0018).
A reference in ``credentials`` also makes the capture mask cookies in WARC (ADR-0016).
"""

from __future__ import annotations

import json
import os
import re
import shutil
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import platformdirs

from .errors import AccessDenied, ConflictError, UsageError
from .events import utc_now

CREDENTIALS_ENV = "MARUVAN_CREDENTIALS_DIR"
BROWSER_PROFILE = "browser_profile"
NAME_PATTERN = r"[A-Za-z0-9][A-Za-z0-9_.-]*"
REF_RE = re.compile(rf"^([a-z][a-z0-9_]*):({NAME_PATTERN})$")
"""A reference ``kind:name``, as in the ``credentials`` list of the project schema."""
NAME_RE = re.compile(rf"^{NAME_PATTERN}$")
PROFILE_INFO = "maruvan-profile.json"
"""Non-secret metadata of a profile: name, browser, dates, hosts (FR-AUTH-02)."""
SESSION_COOKIES = "maruvan-session-cookies.json"
"""Session cookies (no expiry date): a browser drops them on restart, Maruvan keeps them."""
PROFILE_LOCK = "maruvan-profile.lock"
"""Locked by the Maruvan process that has the profile open; the OS frees it with the process."""
CHROME_WINDOWS_LOCK = "lockfile"
"""Chrome on Windows keeps this file open while it runs with the profile."""
PRIVATE_DIR = 0o700
PRIVATE_FILE = 0o600

if sys.platform == "win32":
    import msvcrt

    def _try_lock(fd: int) -> bool:
        os.lseek(fd, 0, os.SEEK_SET)
        try:
            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
        except OSError:
            return False
        return True

    def _unlock(fd: int) -> None:
        os.lseek(fd, 0, os.SEEK_SET)
        msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)

else:
    import fcntl

    def _try_lock(fd: int) -> bool:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            return False
        return True

    def _unlock(fd: int) -> None:
        fcntl.flock(fd, fcntl.LOCK_UN)


def default_credentials_root() -> Path:
    env = os.environ.get(CREDENTIALS_ENV)
    if env:
        return Path(env).expanduser()
    return platformdirs.user_data_path("maruvan", appauthor=False) / "credentials"


def parse_ref(ref: str) -> tuple[str, str]:
    """``kind:name`` as ``(kind, name)``."""
    match = REF_RE.match(ref)
    if match is None:
        raise UsageError(f"{ref!r} is not a credentials reference such as browser_profile:work")
    return match.group(1), match.group(2)


def check_name(name: str) -> str:
    if not NAME_RE.match(name):
        raise UsageError(
            f"{name!r} is not a valid credentials name: use Latin letters, digits, '_', '.' "
            "and '-', starting with a letter or a digit"
        )
    return name


def make_private(path: Path) -> None:
    """Create a folder that only the OS user can open, or tighten an existing one.

    Windows ignores the mode: there the folder inherits the access list of the user's
    profile folder, which other users cannot read.
    """
    path.mkdir(mode=PRIVATE_DIR, parents=True, exist_ok=True)
    if os.name == "posix" and path.stat().st_mode & 0o777 != PRIVATE_DIR:
        path.chmod(PRIVATE_DIR)


def write_private(path: Path, text: str) -> None:
    """Write a file readable only by the OS user, replacing it atomically."""
    tmp = path.with_name(path.name + ".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, PRIVATE_FILE)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(text)
    os.replace(tmp, path)


@dataclass(frozen=True)
class BrowserProfile:
    """A persistent browser profile with the user's login (FR-AUTH-05)."""

    name: str
    path: Path

    @property
    def ref(self) -> str:
        return f"{BROWSER_PROFILE}:{self.name}"

    def exists(self) -> bool:
        return self.path.is_dir()

    @contextmanager
    def lock(self) -> Iterator[None]:
        """Hold the profile: a second user, in this process or another, gets ConflictError.

        A browser started with a profile that is already open does not always say so:
        on Windows the second Chrome hands over to the running one and quits, and only
        "browser has been closed" is reported. The lock settles it before the browser
        starts, the same way on every OS.
        """
        busy = ConflictError(f"{self.ref} is open in another browser window; close it and retry")
        if sys.platform == "win32":
            try:  # a stale lockfile of a crashed Chrome can be removed, a held one cannot
                (self.path / CHROME_WINDOWS_LOCK).unlink(missing_ok=True)
            except PermissionError:
                raise busy from None
        fd = os.open(self.path / PROFILE_LOCK, os.O_RDWR | os.O_CREAT, PRIVATE_FILE)
        try:
            if not _try_lock(fd):
                raise busy
            try:
                yield
            finally:
                _unlock(fd)
        finally:
            os.close(fd)

    def info(self) -> dict[str, Any]:
        try:
            data = json.loads((self.path / PROFILE_INFO).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        return data if isinstance(data, dict) else {}

    def update_info(self, **changes: Any) -> dict[str, Any]:
        info = {"kind": BROWSER_PROFILE, "name": self.name, **self.info(), **changes}
        write_private(self.path / PROFILE_INFO, json.dumps(info, ensure_ascii=False, indent=2))
        return info

    def session_cookies(self) -> list[dict[str, Any]]:
        try:
            data = json.loads((self.path / SESSION_COOKIES).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return []
        return [item for item in data if isinstance(item, dict)] if isinstance(data, list) else []

    def save_session_cookies(self, cookies: list[dict[str, Any]]) -> None:
        write_private(self.path / SESSION_COOKIES, json.dumps(cookies))

    def describe(self) -> dict[str, Any]:
        """Metadata for ``maruvan auth list``: never cookie values."""
        info = self.info()
        return {
            "credential": self.ref,
            "kind": BROWSER_PROFILE,
            "name": self.name,
            "path": str(self.path),
            "browser": info.get("browser"),
            "created_at": info.get("created_at"),
            "last_login_at": info.get("last_login_at"),
            "last_used_at": info.get("last_used_at"),
            "hosts": info.get("hosts") or [],
        }


class CredentialStore:
    """Credentials of this OS user: ``<user data>/maruvan/credentials`` (FR-AUTH-05)."""

    def __init__(self, root: Path | None = None) -> None:
        self.root = root if root is not None else default_credentials_root()

    @property
    def profiles_dir(self) -> Path:
        return self.root / "browser_profiles"

    def browser_profile(self, name: str) -> BrowserProfile:
        return BrowserProfile(check_name(name), self.profiles_dir / name)

    def create_browser_profile(self, name: str) -> tuple[BrowserProfile, bool]:
        """The profile ``name``, created if needed: ``(profile, created)``."""
        profile = self.browser_profile(name)
        created = not profile.exists()
        make_private(self.root)
        make_private(self.profiles_dir)
        make_private(profile.path)
        if created:
            profile.update_info(created_at=utc_now())
        return profile, created

    def browser_profiles(self) -> list[BrowserProfile]:
        if not self.profiles_dir.is_dir():
            return []
        return [
            BrowserProfile(path.name, path)
            for path in sorted(self.profiles_dir.iterdir())
            if path.is_dir() and NAME_RE.match(path.name)
        ]

    def remove_browser_profile(self, name: str) -> bool:
        profile = self.browser_profile(name)
        if not profile.exists():
            return False
        with profile.lock():  # not while a capture or a login uses it
            pass
        shutil.rmtree(profile.path)
        return True


@dataclass(frozen=True)
class Credentials:
    """Credentials of one job: only the references its project lists (``CredentialAccessor``)."""

    refs: tuple[str, ...] = ()
    store: CredentialStore = field(default_factory=CredentialStore)

    def require(self, ref: str, kind: str) -> str:
        """The name of a listed reference of ``kind``."""
        ref_kind, name = parse_ref(ref)
        if ref_kind != kind:
            raise UsageError(f"{ref} is not a credential of kind {kind}")
        if ref not in self.refs:
            raise UsageError(
                f"{ref} is not listed in the project's credentials; add `credentials: [{ref}]` "
                "so that cookies are masked in WARC (ADR-0016)"
            )
        return name

    def browser_profile(self, ref: str) -> BrowserProfile:
        """A listed browser profile that exists on this machine (FR-AUTH-05)."""
        profile = self.store.browser_profile(self.require(ref, BROWSER_PROFILE))
        if not profile.exists():
            raise AccessDenied(
                f"no browser profile {profile.name!r} on this machine: log in first with "
                f"`maruvan auth login browser --label {profile.name} --url URL`"
            )
        make_private(profile.path)
        return profile


__all__ = [
    "BROWSER_PROFILE",
    "CREDENTIALS_ENV",
    "BrowserProfile",
    "CredentialStore",
    "Credentials",
    "check_name",
    "default_credentials_root",
    "make_private",
    "parse_ref",
]
