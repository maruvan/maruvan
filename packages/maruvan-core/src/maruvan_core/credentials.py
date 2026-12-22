"""Credentials referenced by projects and kept on this machine (FR-AUTH-01, FR-AUTH-05).

A project lists references such as ``browser_profile:work`` in ``credentials``; secrets stay
outside project files, packages, logs and WARC (FR-AUTH-04). A browser profile is a folder
that only the OS user can open (mode 0700): the user logs in there with
``maruvan auth login browser`` and Maruvan never sees the password (ADR-0018).
A client certificate (``client_cert:NAME``) is a PEM certificate and key in a folder of the
same kind, bound to the hosts it was issued for (ADR-0021).
A login with an application password (``app_password:NAME``), such as a WordPress
application password, and an API key (``api_key:NAME``), such as a Google API key for public
Drive files, are kept in the keyring of the operating system (FR-AUTH-02, ADR-0034): the
folder of the credential has only a reference to the entry. The environment of a run can
give the secret instead and wins over the keyring (FR-CLI-07). The passphrase of an encrypted
certificate key works the same way.
A Telegram session (``telegram:NAME``) is a folder of the same kind with the session file
of the MTProto client and the api_id/api_hash it was created with; the user logs in with
``maruvan auth login telegram`` and types the phone, code and password in the terminal
(FR-AUTH-06, ADR-0003).
Cookies of a login (``cookies:NAME``) come from a ``cookies.txt`` file the user exported from
a browser: the folder keeps those of the sites the user named, and only these sites get them
(FR-AUTH-12, ADR-0035).
An application password or an API key goes only to the sites the user bound it to with
``maruvan auth add``, and any credential can be kept to some strategies: a project file, which
may come from somebody else, names a credential but never decides where it goes (FR-AUTH-11,
ADR-0033).
A reference in ``credentials`` also makes the capture mask cookies in WARC (ADR-0016).
"""

from __future__ import annotations

import datetime as dt
import json
import os
import re
import shlex
import shutil
import ssl
import sys
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import platformdirs

from . import secretstore
from .cookies import StoredCookie, cookies_txt, parse_cookies_txt
from .errors import AccessDenied, ConflictError, MaruvanError, UsageError
from .events import utc_now
from .hosts import HOST_RE, ascii_host, check_host, covers, host_allowed

CREDENTIALS_ENV = "MARUVAN_CREDENTIALS_DIR"
BROWSER_PROFILE = "browser_profile"
CLIENT_CERT = "client_cert"
APP_PASSWORD = "app_password"
"""A login and an application password for HTTP Basic (FR-AUTH-01)."""
API_KEY = "api_key"
"""A key of a web API that names the caller, not a user (FR-AUTH-01)."""
CERT_FILE = "cert.pem"
KEY_FILE = "key.pem"
CERT_INFO = "maruvan-credential.json"
"""Non-secret metadata of a client certificate: hosts, subject, issuer, expiry, dates."""
TELEGRAM = "telegram"
COOKIES = "cookies"
"""Cookies of a login, imported from ``cookies.txt`` (FR-AUTH-12, ADR-0035)."""
COOKIES_FILE = "cookies.txt"
COOKIES_INFO = "maruvan-credential.json"
"""Non-secret metadata of imported cookies: hosts, strategies, dates."""
MAX_COOKIES_FILE = 20_000_000
"""Bytes of an export: larger files are something else."""
SECRET_KINDS = (APP_PASSWORD, API_KEY)
"""Kinds whose secret is one line: in the OS keyring or in the environment. The folder of
the credential keeps where it may go."""
KINDS = frozenset({BROWSER_PROFILE, CLIENT_CERT, APP_PASSWORD, API_KEY, TELEGRAM, COOKIES})
"""Kinds of credentials this release resolves; a strategy declares those it uses as
``credentials:<kind>`` in its permissions (FR-PLG-04)."""
BINDING_INFO = "maruvan-credential.json"
"""Non-secret metadata of an application password or an API key: hosts, strategies, dates."""
TELEGRAM_API_FILE = "api.json"
"""api_id and api_hash of the Telegram application the session was created with (secret)."""
TELEGRAM_INFO = "maruvan-credential.json"
"""Non-secret metadata of a Telegram session: client, data center, dates; never the phone."""
TELEGRAM_LOCK = "maruvan-session.lock"
"""Locked by the Maruvan process that uses the session: a session file has one user."""
PASSWORD_ENV_PREFIX = "MARUVAN_CRED_"
"""Secrets of credentials come from ``MARUVAN_CRED_<NAME>`` (FR-CLI-07): the passphrase of
an encrypted key, ``LOGIN:PASSWORD`` of an application password, an API key."""
SECRET_FILE_SUFFIX = "_FILE"
"""``MARUVAN_CRED_<NAME>_FILE`` names a file with the secret instead (FR-CLI-07)."""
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


def secret_env(name: str) -> str:
    """The environment variable with the secret of the credential ``name``."""
    return PASSWORD_ENV_PREFIX + re.sub(r"[^A-Z0-9]", "_", name.upper())


def make_private(path: Path) -> None:
    """Create a folder that only the OS user can open, or tighten an existing one.

    Windows ignores the mode: there the folder inherits the access list of the user's
    profile folder, which other users cannot read.
    """
    path.mkdir(mode=PRIVATE_DIR, parents=True, exist_ok=True)
    if os.name == "posix" and path.stat().st_mode & 0o777 != PRIVATE_DIR:
        path.chmod(PRIVATE_DIR)


def write_private(path: Path, text: str | bytes) -> None:
    """Write a file readable only by the OS user, replacing it atomically."""
    data = text.encode("utf-8") if isinstance(text, str) else text
    tmp = path.with_name(path.name + ".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, PRIVATE_FILE)
    with os.fdopen(fd, "wb") as fh:
        fh.write(data)
    os.replace(tmp, path)


def _decode_certificate(path: Path) -> dict[str, Any]:
    """Subject, issuer and expiry of a PEM certificate, for listings; empty if unreadable."""
    decode = getattr(ssl._ssl, "_test_decode_cert", None)  # type: ignore[attr-defined]
    if decode is None:
        return {}
    try:
        data = decode(str(path))
    except Exception:
        return {}

    def name(field: str) -> str | None:
        parts = [f"{k}={v}" for rdn in data.get(field, ()) for k, v in rdn]
        return ", ".join(parts) or None

    return {"subject": name("subject"), "issuer": name("issuer"), "not_after": data.get("notAfter")}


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
            "strategies": info.get("strategies") or [],
        }


@dataclass(frozen=True)
class ClientCertificate:
    """A TLS client certificate bound to hosts (ADR-0021)."""

    name: str
    path: Path

    @property
    def ref(self) -> str:
        return f"{CLIENT_CERT}:{self.name}"

    @property
    def cert_file(self) -> Path:
        return self.path / CERT_FILE

    @property
    def key_file(self) -> Path | None:
        """The key, unless it sits in the certificate file."""
        key = self.path / KEY_FILE
        return key if key.exists() else None

    @property
    def password_env(self) -> str:
        return secret_env(self.name)

    def exists(self) -> bool:
        return self.cert_file.is_file()

    def info(self) -> dict[str, Any]:
        try:
            data = json.loads((self.path / CERT_INFO).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        return data if isinstance(data, dict) else {}

    def update_info(self, **changes: Any) -> dict[str, Any]:
        info = {"kind": CLIENT_CERT, "name": self.name, **self.info(), **changes}
        write_private(self.path / CERT_INFO, json.dumps(info, ensure_ascii=False, indent=2))
        return info

    @property
    def hosts(self) -> list[str]:
        return [str(host) for host in self.info().get("hosts") or []]

    def password(self) -> str:
        """The passphrase from the environment, else from the OS keyring; asked for only if
        the key is encrypted.

        Without either the error names the variable, instead of OpenSSL asking on the
        terminal.
        """
        value = os.environ.get(self.password_env)
        if value is None:
            value = _keyring_secret(self.ref, self.info(), self.password_env)
        if value is None:
            raise UsageError(
                f"the key of {self.ref} is encrypted: set {self.password_env} to its passphrase"
            )
        return value

    def load_into(self, context: ssl.SSLContext, passphrase: str | None = None) -> None:
        """Add the certificate and key to a TLS context."""
        key = self.key_file
        try:
            context.load_cert_chain(
                str(self.cert_file),
                str(key) if key else None,
                password=self.password if passphrase is None else passphrase,
            )
        except ssl.SSLError as exc:
            source = "" if passphrase is not None else f" in {self._passphrase_source()}"
            raise UsageError(
                f"{self.ref}: the certificate and key do not match or the passphrase{source} "
                f"is wrong ({exc.reason or exc})"
            ) from None

    def _passphrase_source(self) -> str:
        in_keyring = self.password_env not in os.environ and secretstore.stored(self.info())
        return "the OS keyring" if in_keyring else self.password_env

    def describe(self) -> dict[str, Any]:
        """Metadata for ``maruvan auth list``: never the key."""
        info = self.info()
        encrypted = bool(info.get("encrypted_key"))
        return {
            "credential": self.ref,
            "kind": CLIENT_CERT,
            "name": self.name,
            "path": str(self.path),
            "hosts": info.get("hosts") or [],
            "strategies": info.get("strategies") or [],
            "subject": info.get("subject"),
            "issuer": info.get("issuer"),
            "not_after": info.get("not_after"),
            "encrypted_key": encrypted,
            "passphrase_in": _secret_in(info) if encrypted else None,
            "created_at": info.get("created_at"),
            "last_used_at": info.get("last_used_at"),
        }


@dataclass(frozen=True)
class TelegramSession:
    """A Telegram user session of the MTProto client (FR-AUTH-06, ADR-0003).

    The folder holds the session file of the client (its auth key: a secret), the api_id
    and api_hash of the application in ``api.json`` and non-secret metadata. Neither the
    phone number nor the code or the 2FA password is ever stored (NFR-PRIV-04).
    """

    name: str
    path: Path

    @property
    def ref(self) -> str:
        return f"{TELEGRAM}:{self.name}"

    def exists(self) -> bool:
        return (self.path / TELEGRAM_API_FILE).is_file()

    def client_file(self, name: str) -> Path:
        """Where the client keeps its session file, such as ``telethon.session``."""
        return self.path / name

    def api(self) -> tuple[int, str]:
        """``(api_id, api_hash)`` saved at login."""
        try:
            data = json.loads((self.path / TELEGRAM_API_FILE).read_text(encoding="utf-8"))
            return int(data["api_id"]), str(data["api_hash"])
        except (OSError, ValueError, KeyError, TypeError):
            raise AccessDenied(
                f"{self.ref} has no saved api_id/api_hash: log in again with "
                f"`maruvan auth login telegram --label {self.name}`"
            ) from None

    def save_api(self, api_id: int, api_hash: str) -> None:
        make_private(self.path)
        write_private(
            self.path / TELEGRAM_API_FILE, json.dumps({"api_id": api_id, "api_hash": api_hash})
        )

    def protect(self) -> None:
        """Tighten the files the client wrote: only the OS user may read them."""
        make_private(self.path)
        if os.name != "posix":
            return
        for item in self.path.iterdir():
            if item.is_file() and item.stat().st_mode & 0o777 != PRIVATE_FILE:
                item.chmod(PRIVATE_FILE)

    @contextmanager
    def lock(self) -> Iterator[None]:
        """Hold the session: two clients on one session file break each other."""
        make_private(self.path)
        fd = os.open(self.path / TELEGRAM_LOCK, os.O_RDWR | os.O_CREAT, PRIVATE_FILE)
        try:
            if not _try_lock(fd):
                raise ConflictError(
                    f"{self.ref} is used by another Maruvan process; wait for it to finish"
                )
            try:
                yield
            finally:
                _unlock(fd)
        finally:
            os.close(fd)

    def info(self) -> dict[str, Any]:
        try:
            data = json.loads((self.path / TELEGRAM_INFO).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        return data if isinstance(data, dict) else {}

    def update_info(self, **changes: Any) -> dict[str, Any]:
        info = {"kind": TELEGRAM, "name": self.name, **self.info(), **changes}
        write_private(self.path / TELEGRAM_INFO, json.dumps(info, ensure_ascii=False, indent=2))
        return info

    def describe(self) -> dict[str, Any]:
        """Metadata for ``maruvan auth list``: never the session, the keys or the phone."""
        info = self.info()
        return {
            "credential": self.ref,
            "kind": TELEGRAM,
            "name": self.name,
            "path": str(self.path),
            "client": info.get("client"),
            "dc": info.get("dc"),
            "strategies": info.get("strategies") or [],
            "created_at": info.get("created_at"),
            "last_login_at": info.get("last_login_at"),
            "last_used_at": info.get("last_used_at"),
        }


@dataclass(frozen=True)
class SecretBinding:
    """Where an application password or an API key may go (FR-AUTH-11); never the secret."""

    kind: str
    name: str
    path: Path

    @property
    def ref(self) -> str:
        return f"{self.kind}:{self.name}"

    @property
    def secret_env(self) -> str:
        return secret_env(self.name)

    def exists(self) -> bool:
        return (self.path / BINDING_INFO).is_file()

    def info(self) -> dict[str, Any]:
        try:
            data = json.loads((self.path / BINDING_INFO).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        return data if isinstance(data, dict) else {}

    @property
    def hosts(self) -> list[str]:
        return [str(host) for host in self.info().get("hosts") or []]

    def describe(self) -> dict[str, Any]:
        """Metadata for ``maruvan auth list``: where the secret is, not its value."""
        info = self.info()
        return {
            "credential": self.ref,
            "kind": self.kind,
            "name": self.name,
            "path": str(self.path),
            "hosts": info.get("hosts") or [],
            "strategies": info.get("strategies") or [],
            "secret_in": _secret_in(info),
            "secret_env": self.secret_env,
            "saved_at": (secretstore.stored(info) or {}).get("saved_at"),
            "created_at": info.get("created_at"),
        }


@dataclass(frozen=True)
class CookieLogin:
    """Cookies of a login to the sites the user named (FR-AUTH-12, ADR-0035)."""

    name: str
    path: Path

    @property
    def ref(self) -> str:
        return f"{COOKIES}:{self.name}"

    @property
    def file(self) -> Path:
        """The cookies, in the format of ``cookies.txt`` (secret)."""
        return self.path / COOKIES_FILE

    def exists(self) -> bool:
        return self.file.is_file()

    def info(self) -> dict[str, Any]:
        try:
            data = json.loads((self.path / COOKIES_INFO).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        return data if isinstance(data, dict) else {}

    def update_info(self, **changes: Any) -> dict[str, Any]:
        info = {"kind": COOKIES, "name": self.name, **self.info(), **changes}
        write_private(self.path / COOKIES_INFO, json.dumps(info, ensure_ascii=False, indent=2))
        return info

    @property
    def hosts(self) -> list[str]:
        return [str(host) for host in self.info().get("hosts") or []]

    def cookies(self) -> list[StoredCookie]:
        try:
            text = self.file.read_text(encoding="utf-8")
        except (OSError, ValueError):
            raise AccessDenied(
                f"the cookies of {self.ref} cannot be read: add them again with "
                f"`{self.add_command(replace=True)}`"
            ) from None
        return parse_cookies_txt(text, self.ref)[0]

    def add_command(self, *, replace: bool = False) -> str:
        hosts = " ".join(f"--host {shlex.quote(host)}" for host in self.hosts) or "--host HOST"
        return f"maruvan auth add {COOKIES} --label {self.name} --file cookies.txt {hosts}" + (
            " --replace" if replace else ""
        )

    def describe(self) -> dict[str, Any]:
        """Metadata for ``maruvan auth list``: how many cookies, never their names or values."""
        info = self.info()
        try:
            cookies = self.cookies()
        except MaruvanError:
            cookies = []
        alive = [cookie for cookie in cookies if not cookie.expired()]
        until = [cookie.expires for cookie in alive]
        last = None if None in until else max((t for t in until if t is not None), default=None)
        return {
            "credential": self.ref,
            "kind": COOKIES,
            "name": self.name,
            "path": str(self.path),
            "hosts": info.get("hosts") or [],
            "strategies": info.get("strategies") or [],
            "cookies": len(alive),
            "expired": len(cookies) - len(alive),
            # when the last of them ends; the site may end the login earlier
            "expires_at": _utc(last) if last else None,
            "created_at": info.get("created_at"),
            "last_used_at": info.get("last_used_at"),
        }


@dataclass(frozen=True)
class CookieImport:
    """What ``add_cookies`` did with a file."""

    login: CookieLogin
    imported: int
    ignored: int
    """Cookies of other sites: they were not copied."""
    unreadable_lines: list[int]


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

    @property
    def certs_dir(self) -> Path:
        return self.root / "client_certs"

    def client_cert(self, name: str) -> ClientCertificate:
        return ClientCertificate(check_name(name), self.certs_dir / name)

    def add_client_cert(
        self,
        name: str,
        cert_file: Path,
        key_file: Path | None,
        hosts: list[str],
        *,
        replace: bool = False,
        passphrase: str | None = None,
        save_passphrase: bool = False,
    ) -> ClientCertificate:
        """Copy a PEM certificate and key into the store after checking that they match.

        The passphrase of an encrypted key is ``passphrase``, else ``MARUVAN_CRED_<NAME>``.
        It is kept only in the OS keyring, and only with ``save_passphrase`` (FR-AUTH-02).
        """
        cert = self.client_cert(name)
        bound = sorted({check_host(host) for host in hosts})
        if not bound:
            raise UsageError("a client certificate needs --host: the sites it is issued for")
        if cert.exists() and not replace:
            raise ConflictError(f"{cert.ref} exists; add --replace to change it")
        for source in (cert_file, key_file):
            if source is not None and not source.is_file():
                raise UsageError(f"{source} is not a file")
        cert_pem = cert_file.read_bytes()
        key_pem = key_file.read_bytes() if key_file is not None else None
        encrypted = b"ENCRYPTED" in (key_pem or cert_pem)
        probe = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        staging = self.root / f".{name}.check"
        make_private(self.root)
        make_private(staging)
        try:
            write_private(staging / CERT_FILE, cert_pem)
            if key_pem is not None:
                write_private(staging / KEY_FILE, key_pem)
            ClientCertificate(name, staging).load_into(probe, passphrase)
            details = _decode_certificate(staging / CERT_FILE)
            make_private(self.certs_dir)
            secret: dict[str, Any] = {}
            if encrypted and passphrase is not None and save_passphrase:
                secret = {"secret": secretstore.save(cert.ref, self.root, passphrase)}
            else:
                _forget(cert.ref, cert.info(), cert.path)
            if cert.path.exists():
                shutil.rmtree(cert.path)
            staging.rename(cert.path)
        finally:
            shutil.rmtree(staging, ignore_errors=True)
        cert.update_info(
            hosts=bound,
            encrypted_key=encrypted,
            created_at=utc_now(),
            **secret,
            **details,
        )
        return cert

    def client_certs(self) -> list[ClientCertificate]:
        if not self.certs_dir.is_dir():
            return []
        return [
            ClientCertificate(path.name, path)
            for path in sorted(self.certs_dir.iterdir())
            if path.is_dir() and NAME_RE.match(path.name)
        ]

    def remove_client_cert(self, name: str) -> bool:
        cert = self.client_cert(name)
        if not cert.path.exists():
            return False
        _forget(cert.ref, cert.info(), cert.path)
        shutil.rmtree(cert.path)
        return True

    def remove_browser_profile(self, name: str) -> bool:
        profile = self.browser_profile(name)
        if not profile.exists():
            return False
        with profile.lock():  # not while a capture or a login uses it
            pass
        shutil.rmtree(profile.path)
        return True

    def secret(self, kind: str, name: str) -> SecretBinding:
        """The binding of ``app_password:NAME`` or ``api_key:NAME`` (FR-AUTH-11)."""
        return SecretBinding(kind, check_name(name), self.root / f"{kind}s" / name)

    def check_binding(
        self, kind: str, name: str, hosts: Iterable[str], *, replace: bool = False
    ) -> list[str]:
        """The hosts of a new binding as they are kept, before a secret is asked for."""
        binding = self.secret(kind, name)
        bound = sorted({check_host(ascii_host(host)) for host in hosts})
        if not bound:
            raise UsageError(f"{binding.ref} needs --host: the sites the secret may go to")
        if binding.exists() and not replace:
            raise ConflictError(
                f"{binding.ref} is bound to {', '.join(binding.hosts)} already; add --replace "
                "to change it"
            )
        return bound

    def bind_secret(
        self,
        kind: str,
        name: str,
        hosts: Iterable[str],
        strategies: Iterable[str] = (),
        *,
        replace: bool = False,
        secret: str | None = None,
        keep_secret: bool = False,
        forget_secret: bool = False,
    ) -> SecretBinding:
        """Name the sites a secret may go to (FR-AUTH-11) and, with ``secret``, keep it in the
        OS keyring (FR-AUTH-02).

        A secret kept earlier stays when the binding is replaced without a new one. It does
        not follow to a site it was not for: ``keep_secret`` says that the user, asked in
        person, wants that. ``forget_secret`` deletes it from the keyring.
        """
        bound = self.check_binding(kind, name, hosts, replace=replace)
        binding = self.secret(kind, name)
        info = binding.info()
        kept = secretstore.stored(info)
        if secret is not None:
            check_secret(kind, secret, f"the secret of {binding.ref}")
        elif kept and not (keep_secret or forget_secret):
            new = [host for host in bound if not any(covers(old, host) for old in binding.hosts)]
            if new:
                raise UsageError(
                    f"the secret of {binding.ref} in the OS keyring is for "
                    f"{', '.join(binding.hosts)}, not for {', '.join(new)}: run this command in "
                    "your own terminal to confirm the new site or to type another secret"
                )
        for folder in (self.root, binding.path.parent, binding.path):
            make_private(folder)
        if secret is not None:
            kept = secretstore.save(binding.ref, self.root, secret)
        elif forget_secret:
            _forget(binding.ref, info, binding.path)
            kept = None
        document = {
            "kind": kind,
            "name": name,
            "hosts": bound,
            "strategies": sorted(set(strategies)),
            "created_at": utc_now(),
            **({"secret": kept} if kept else {}),
        }
        write_private(
            binding.path / BINDING_INFO, json.dumps(document, ensure_ascii=False, indent=2)
        )
        return binding

    def secrets(self) -> list[SecretBinding]:
        found = [
            SecretBinding(kind, path.name, path)
            for kind in SECRET_KINDS
            if (self.root / f"{kind}s").is_dir()
            for path in sorted((self.root / f"{kind}s").iterdir())
            if NAME_RE.match(path.name)
        ]
        return [binding for binding in found if binding.exists()]

    def remove_secret(self, kind: str, name: str) -> bool:
        binding = self.secret(kind, name)
        if not binding.exists():
            return False
        _forget(binding.ref, binding.info(), binding.path)
        shutil.rmtree(binding.path)
        return True

    def strategies(self, kind: str, name: str) -> list[str]:
        """Strategies the credential is kept to; empty: any that declares its kind."""
        found: BrowserProfile | ClientCertificate | TelegramSession | SecretBinding | CookieLogin
        if kind == BROWSER_PROFILE:
            found = self.browser_profile(name)
        elif kind == CLIENT_CERT:
            found = self.client_cert(name)
        elif kind == TELEGRAM:
            found = self.telegram_session(name)
        elif kind == COOKIES:
            found = self.cookie_login(name)
        else:
            found = self.secret(kind, name)
        return [str(item) for item in found.info().get("strategies") or []]

    @property
    def telegram_dir(self) -> Path:
        return self.root / "telegram"

    def telegram_session(self, name: str) -> TelegramSession:
        return TelegramSession(check_name(name), self.telegram_dir / name)

    def create_telegram_session(self, name: str) -> TelegramSession:
        """An empty session folder for a new login; an existing login is a conflict."""
        session = self.telegram_session(name)
        if session.exists():
            raise ConflictError(
                f"{session.ref} exists; log out first with `maruvan auth logout {session.ref}`"
            )
        make_private(self.root)
        make_private(self.telegram_dir)
        make_private(session.path)
        return session

    def telegram_sessions(self) -> list[TelegramSession]:
        if not self.telegram_dir.is_dir():
            return []
        found = [
            TelegramSession(path.name, path)
            for path in sorted(self.telegram_dir.iterdir())
            if path.is_dir() and NAME_RE.match(path.name)
        ]
        return [session for session in found if session.exists()]

    def remove_telegram_session(self, name: str) -> bool:
        session = self.telegram_session(name)
        if not session.path.exists():
            return False
        with session.lock():  # not while a capture uses it
            pass
        shutil.rmtree(session.path)
        return True

    @property
    def cookies_dir(self) -> Path:
        return self.root / COOKIES

    def cookie_login(self, name: str) -> CookieLogin:
        return CookieLogin(check_name(name), self.cookies_dir / name)

    def add_cookies(
        self,
        name: str,
        file: Path,
        hosts: Iterable[str],
        strategies: Iterable[str] = (),
        *,
        replace: bool = False,
    ) -> CookieImport:
        """Copy the cookies that go to ``hosts`` from a ``cookies.txt`` file (FR-AUTH-12).

        The rest of the file is left out: an export has the logins of every site.
        """
        login = self.cookie_login(name)
        bound = sorted({check_host(ascii_host(host)) for host in hosts})
        if not bound:
            raise UsageError(f"{login.ref} needs --host: the sites the cookies are for")
        if login.exists() and not replace:
            raise ConflictError(f"{login.ref} exists; add --replace to change it")
        try:
            size = file.stat().st_size if file.is_file() else None
            if size is None:
                raise UsageError(f"{file} is not a file")
            if size > MAX_COOKIES_FILE:
                raise UsageError(f"{file} is too large to be a cookies.txt file")
            text = file.read_text(encoding="utf-8")
        except OSError as exc:
            raise UsageError(f"cannot read {file}: {exc.strerror or exc}") from None
        except UnicodeDecodeError:
            raise UsageError(f"{file} is not a text file in UTF-8") from None
        found, unreadable = parse_cookies_txt(text, str(file))
        kept = [cookie for cookie in found if any(cookie.reaches(host) for host in bound)]
        sites = ", ".join(bound)
        if not kept:
            raise UsageError(
                f"{file} has no cookies for {sites}: log in to the site in the browser, open "
                "its page and export the cookies there"
            )
        if all(cookie.expired() for cookie in kept):
            raise UsageError(
                f"the cookies for {sites} in {file} have expired: log in to the site in the "
                "browser again and export them anew"
            )
        for folder in (self.root, self.cookies_dir):
            make_private(folder)
        if login.path.exists():  # the old cookies never stay with the new sites
            shutil.rmtree(login.path)
        make_private(login.path)
        login.update_info(hosts=bound, strategies=sorted(set(strategies)), created_at=utc_now())
        write_private(login.file, cookies_txt(kept))
        return CookieImport(login, len(kept), len(found) - len(kept), unreadable)

    def cookie_logins(self) -> list[CookieLogin]:
        if not self.cookies_dir.is_dir():
            return []
        found = [
            CookieLogin(path.name, path)
            for path in sorted(self.cookies_dir.iterdir())
            if path.is_dir() and NAME_RE.match(path.name)
        ]
        return [login for login in found if login.exists()]

    def remove_cookies(self, name: str) -> bool:
        login = self.cookie_login(name)
        if not login.path.exists():
            return False
        shutil.rmtree(login.path)
        return True


@dataclass(frozen=True)
class AppPassword:
    """A login and an application password for HTTP Basic."""

    name: str
    login: str
    password: str = field(repr=False)

    @property
    def ref(self) -> str:
        return f"{APP_PASSWORD}:{self.name}"


@dataclass(frozen=True)
class Credentials:
    """Credentials of one job: only the references its project lists (``CredentialAccessor``)."""

    refs: tuple[str, ...] = ()
    store: CredentialStore = field(default_factory=CredentialStore)
    allowed: frozenset[str] | None = None
    """Kinds the strategy declares in its permissions; ``None``: any (FR-PLG-04)."""
    strategy: str | None = None
    """Id of the strategy that runs, for credentials kept to some strategies (FR-AUTH-11)."""
    target_host: str | None = None
    """Host of ``target.url``: where a secret goes when the strategy names no other host."""
    target_scheme: str | None = None
    unverified: str | None = None
    """Why the project cannot be sure whom it talks to over TLS, if so."""
    diverted: bool = False
    """The project sends its requests through a proxy or to fixed addresses."""

    def require(self, ref: str, kind: str) -> str:
        """The name of a listed reference of ``kind``."""
        ref_kind, name = parse_ref(ref)
        if ref_kind != kind:
            raise UsageError(f"{ref} is not a credential of kind {kind}")
        if self.allowed is not None and kind not in self.allowed:
            raise UsageError(
                f"{ref}: the strategy does not declare credentials:{kind} in its permissions "
                "(FR-PLG-04)"
            )
        if ref not in self.refs:
            raise UsageError(
                f"{ref} is not listed in the project's credentials; add `credentials: [{ref}]` "
                "so that cookies are masked in WARC (ADR-0016)"
            )
        kept_to = self.store.strategies(kind, name)
        if kept_to and self.strategy not in kept_to:
            raise AccessDenied(
                f"{ref} is only for {', '.join(kept_to)} on this computer, and the project uses "
                f"{self.strategy or 'no strategy'} (FR-AUTH-11)"
            )
        return name

    def _bound_secret(self, ref: str, kind: str, host: str | None) -> str:
        """The name of a listed secret that may go to ``host`` (FR-AUTH-11).

        The project file chooses the site, and it may come from somebody else: the user says
        once, outside the project, where the secret may go.
        """
        name = self.require(ref, kind)
        site = ascii_host(host or self.target_host or "")
        known = HOST_RE.match(site) is not None
        shown = site if known else repr(site)
        bound = self.store.secret(kind, name).hosts
        add = f"maruvan auth add {kind} --label {name}"
        if not bound:
            raise AccessDenied(
                f"{ref} is not bound to a site: Maruvan sends a secret only to the sites the "
                f"user named. If it is for {shown}, the user runs once: "
                f"`{add} --host {site if known else 'HOST'}` (FR-AUTH-11)"
            )
        if not host_allowed(site, bound):
            raise AccessDenied(
                f"{ref} is only for {', '.join(bound)}, and this project would send it to "
                f"{shown}: it was not sent. If the secret is for that site too, the user adds "
                f"it with `{add} --replace` and a --host for each site (FR-AUTH-11)"
            )
        if self.unverified:
            raise UsageError(
                f"{ref} is not sent: {self.unverified}, so another server could answer for "
                f"{shown} and read it. For a private CA set network.ca_bundle to its certificate"
            )
        return name

    def browser_profile(self, ref: str) -> BrowserProfile:
        """A listed browser profile that exists on this machine (FR-AUTH-05)."""
        profile = self.store.browser_profile(self.require(ref, BROWSER_PROFILE))
        if self.unverified and self.diverted:
            # any site of the profile could be asked for, and its cookies would go to the
            # proxy or the address that the project names
            raise UsageError(
                f"{ref} is not used: {self.unverified} and the project sends its requests "
                "through network.proxy or network.host_overrides, so that server could read "
                "the cookies of the login. Remove one of them (FR-AUTH-11)"
            )
        if not profile.exists():
            raise AccessDenied(
                f"no browser profile {profile.name!r} on this machine: log in first with "
                f"`maruvan auth login browser --label {profile.name} --url URL`"
            )
        make_private(profile.path)
        return profile

    def client_certs(self) -> list[ClientCertificate]:
        """Client certificates the project lists: each is used for its own hosts (ADR-0021)."""
        found = []
        for ref in self.refs:
            kind, _ = parse_ref(ref)
            if kind != CLIENT_CERT:
                continue
            cert = self.store.client_cert(self.require(ref, CLIENT_CERT))
            if not cert.exists():
                raise AccessDenied(
                    f"no client certificate {cert.name!r} on this machine: add it with "
                    f"`maruvan auth add client_cert --label {cert.name} --cert FILE --key FILE "
                    "--host HOST`"
                )
            make_private(cert.path)
            found.append(cert)
        return found

    def cookie_logins(self) -> list[CookieLogin]:
        """Imported cookies the project lists: each goes only to its own sites (FR-AUTH-12).

        One of them must be for the site of the project: otherwise the capture would run
        without the login, and nobody would notice.
        """
        found: list[CookieLogin] = []
        for ref in self.refs:
            if parse_ref(ref)[0] != COOKIES:
                continue
            login = self.store.cookie_login(self.require(ref, COOKIES))
            if not login.exists():
                raise AccessDenied(
                    f"no cookies {login.name!r} on this computer: the user exports them from "
                    f"their browser and runs once: `{login.add_command()}`"
                )
            for other in found:
                if any(covers(a, b) or covers(b, a) for a in login.hosts for b in other.hosts):
                    raise UsageError(
                        f"{other.ref} and {ref} are for the same site: list one of them in the "
                        "project"
                    )
            if all(cookie.expired() for cookie in login.cookies()):
                raise AccessDenied(
                    f"the cookies of {ref} have expired: the user logs in to the site in their "
                    f"browser, exports them again and runs `{login.add_command(replace=True)}`"
                )
            make_private(login.path)
            found.append(login)
        if not found:
            return []
        refs = ", ".join(login.ref for login in found)
        hosts = [host for login in found for host in login.hosts]
        site = ascii_host(self.target_host or "")
        if not host_allowed(site, hosts):
            raise AccessDenied(
                f"{refs}: only for {', '.join(hosts)}, and the project is about {site or 'no site'}"
                ": the cookies were not sent. If they are for that site too, the user adds them "
                "again with `maruvan auth add cookies --replace` and a --host for each site "
                "(FR-AUTH-11)"
            )
        if self.unverified:
            raise UsageError(
                f"{refs}: not sent: {self.unverified}, so another server could answer for "
                f"{site} and read the cookies. For a private CA set network.ca_bundle to its "
                "certificate"
            )
        if self.diverted and self.target_scheme != "https":
            raise UsageError(
                f"{refs}: not sent: {site} is opened without HTTPS and through network.proxy or "
                "network.host_overrides of the project, so that server could read the cookies. "
                "Set the proxy in the environment (HTTP_PROXY) instead (FR-AUTH-11)"
            )
        return found

    def app_password(self, ref: str, host: str | None = None) -> AppPassword:
        """A listed login with an application password (FR-AUTH-01, FR-CLI-07).

        ``host`` is the site the login goes to, by default the one of ``target.url``; the
        user must have bound the secret to it (FR-AUTH-11).

        The secret ``LOGIN:PASSWORD`` comes from ``MARUVAN_CRED_<NAME>``, from the file named
        by ``MARUVAN_CRED_<NAME>_FILE``, or from the OS keyring. Error messages never repeat
        it.
        """
        name = self._bound_secret(ref, APP_PASSWORD, host)
        value, source = self._secret_value(ref, APP_PASSWORD, name, "LOGIN:PASSWORD")
        login, password = check_secret(APP_PASSWORD, value, source)
        return AppPassword(name, login, password)

    def api_key(self, ref: str, host: str | None = None) -> str:
        """A listed API key (FR-AUTH-01, FR-CLI-07).

        ``host`` is the site the key goes to, by default the one of ``target.url``; the user
        must have bound the key to it (FR-AUTH-11).

        The key comes from ``MARUVAN_CRED_<NAME>``, from the file named by
        ``MARUVAN_CRED_<NAME>_FILE``, or from the OS keyring. Error messages never repeat it.
        """
        name = self._bound_secret(ref, API_KEY, host)
        value, source = self._secret_value(ref, API_KEY, name, "the key")
        return check_secret(API_KEY, value, source)[0]

    def _secret_value(self, ref: str, kind: str, name: str, what: str) -> tuple[str, str]:
        """The secret and where it came from: the environment of this run wins (FR-CLI-07)."""
        variable = secret_env(name)
        value = _env_secret(ref, variable)
        if value and value.strip():
            return value, f"{variable} of {ref}"
        binding = self.store.secret(kind, name)
        value = _keyring_secret(ref, binding.info(), variable)
        if value:
            return value, f"the OS keyring entry of {ref}"
        hosts = " ".join(f"--host {shlex.quote(host)}" for host in binding.hosts)
        raise AccessDenied(
            f"{ref} needs its secret: the user saves it once in the OS keyring with "
            f"`maruvan auth add {kind} --label {name} {hosts} --replace`, in their own "
            f"terminal, or sets {variable} (or {variable}{SECRET_FILE_SUFFIX}, a file) to "
            f"{what} before the run"
        )

    def telegram_session(self, ref: str) -> TelegramSession:
        """A listed Telegram session that exists on this machine (FR-AUTH-06)."""
        session = self.store.telegram_session(self.require(ref, TELEGRAM))
        if not session.exists():
            raise AccessDenied(
                f"no Telegram login {session.name!r} on this machine: the user logs in first, "
                f"in their own terminal, with `maruvan auth login telegram --label {session.name}`"
            )
        session.protect()
        return session


def check_secret(kind: str, value: str, source: str) -> tuple[str, ...]:
    """The parts of a secret, checked: login and password, or the key alone.

    ``source`` names the secret in an error, which never repeats it.
    """
    text = value.strip()
    if kind == API_KEY:
        if not text or any(c.isspace() for c in text):
            raise UsageError(f"{source} must hold one key without spaces")
        return (text,)
    login, colon, password = text.partition(":")
    if not colon or not login.strip() or not password.strip() or "\n" in text:
        raise UsageError(f"{source} must hold LOGIN:PASSWORD")
    return login.strip(), password.strip()


def _utc(moment: int) -> str:
    return dt.datetime.fromtimestamp(moment, dt.UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _secret_in(info: dict[str, Any]) -> str:
    """Where a run finds the secret when its environment does not have it."""
    return secretstore.STORE if secretstore.stored(info) else "environment"


def _keyring_secret(ref: str, info: dict[str, Any], variable: str) -> str | None:
    """The secret in the OS keyring, if the metadata says it is there (FR-AUTH-02)."""
    try:
        value = secretstore.read(info)
    except secretstore.KeyringUnavailable as exc:
        raise AccessDenied(
            f"the secret of {ref} is in the OS keyring and could not be read: {exc}. Unlock "
            f"the keyring, or set {variable} for this run"
        ) from None
    if value is None and secretstore.stored(info):
        kind, name = parse_ref(ref)
        raise AccessDenied(
            f"the secret of {ref} is no longer in the OS keyring: the user saves it again with "
            f"`maruvan auth add {kind} --label {name} --replace …` in their own terminal, or "
            f"sets {variable} for this run"
        )
    return value


def _forget(ref: str, info: dict[str, Any], folder: Path) -> None:
    """Delete the secret of a credential from the OS keyring before its folder goes."""
    try:
        secretstore.forget(info)
    except secretstore.KeyringUnavailable as exc:
        raise AccessDenied(
            f"nothing was changed: the secret of {ref} is still in the OS keyring, and {exc}. "
            f"Unlock the keyring and try again; if it is gone for good, delete {folder}"
        ) from None


def _env_secret(ref: str, variable: str) -> str | None:
    """The secret in ``variable``, else in the file named by ``variable_FILE``."""
    value = os.environ.get(variable)
    secret_file = os.environ.get(variable + SECRET_FILE_SUFFIX)
    if not value and secret_file:
        try:
            value = Path(secret_file).read_text(encoding="utf-8").rstrip("\r\n")
        except OSError as exc:
            raise AccessDenied(
                f"cannot read {variable}{SECRET_FILE_SUFFIX} of {ref}: "
                f"{exc.strerror or type(exc).__name__}"
            ) from None
    return value


__all__ = [
    "API_KEY",
    "APP_PASSWORD",
    "BROWSER_PROFILE",
    "CLIENT_CERT",
    "COOKIES",
    "CREDENTIALS_ENV",
    "SECRET_KINDS",
    "TELEGRAM",
    "AppPassword",
    "BrowserProfile",
    "ClientCertificate",
    "CookieImport",
    "CookieLogin",
    "CredentialStore",
    "Credentials",
    "SecretBinding",
    "TelegramSession",
    "check_host",
    "check_name",
    "check_secret",
    "default_credentials_root",
    "host_allowed",
    "make_private",
    "parse_ref",
    "secret_env",
]
