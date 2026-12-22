"""Secrets of credentials in the keyring of the operating system (FR-AUTH-02, ADR-0034).

The macOS Keychain, the Windows Credential Manager or the Secret Service of a Linux desktop
keeps the secret: ``LOGIN:PASSWORD`` of an application password, an API key, the passphrase of
an encrypted certificate key. The credentials folder keeps a reference to the entry and the
metadata that is not secret. Only ``maruvan auth add`` writes here.

The library ``keyring`` picks the keyring of the system. A backend it would not recommend by
itself, such as one that writes a plain text file, counts as no keyring: the environment is
better than a file the user does not know about.
"""

from __future__ import annotations

import threading
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING, Any

import platformdirs

from .errors import AccessDenied
from .events import utc_now

if TYPE_CHECKING:
    from keyring.backend import KeyringBackend

SERVICE = "maruvan"
ACCOUNT = "maruvan"
STORE = "keyring"
"""Value of ``store`` in the reference: the only place besides the environment so far."""
KEYRING_TIMEOUT = 120.0
"""Seconds to wait for the keyring: it may be asking the user for a permission in a window,
and a capture without a person at the screen must not wait for that forever."""
RECOMMENDED = 1
"""The least priority of a backend that ``keyring`` recommends."""
_NAMES = {
    "keyring.backends.macOS": "the macOS Keychain",
    "keyring.backends.Windows": "the Windows Credential Manager",
    "keyring.backends.SecretService": "the Secret Service keyring",
    "keyring.backends.libsecret": "the Secret Service keyring",
    "keyring.backends.kwallet": "KWallet",
}


class KeyringUnavailable(AccessDenied):
    """There is no OS keyring here, it is locked, or it did not answer (exit code 4)."""


def _backend() -> tuple[KeyringBackend, KeyringBackend]:
    """The backend to read with and the one to write with.

    With several keyrings on one system ``keyring`` chains them. Reading asks all of them;
    writing goes to the first one only, never on to a file further down the chain.
    """
    try:
        import keyring
        from keyring.backends.chainer import ChainerBackend

        reader = keyring.get_keyring()
        writer = reader
        if isinstance(reader, ChainerBackend) and reader.backends:
            writer = reader.backends[0]
        usable = writer.priority >= RECOMMENDED
    except Exception as exc:  # a broken backend or configuration of keyring
        raise KeyringUnavailable(
            f"the OS keyring cannot be used: {type(exc).__name__}: {exc}"
        ) from None
    if not usable:
        raise KeyringUnavailable("this computer has no OS keyring that Maruvan can use")
    return reader, writer


def _title(backend: KeyringBackend) -> str:
    module = type(backend).__module__
    return next(
        (name for prefix, name in _NAMES.items() if module.startswith(prefix)), backend.name
    )


def keyring_name() -> str:
    """The keyring of this computer in words; ``KeyringUnavailable`` without one."""
    return _title(_backend()[1])


def _wait[T](title: str, call: Callable[[], T], secret: str | None = None) -> T:
    """The answer of the keyring, waited for a limited time; errors never hold the secret."""
    done: list[T] = []
    failed: list[Exception] = []

    def work() -> None:
        try:
            done.append(call())
        except Exception as exc:
            failed.append(exc)

    thread = threading.Thread(target=work, name="maruvan-keyring", daemon=True)
    thread.start()
    thread.join(KEYRING_TIMEOUT)
    if failed:
        text = f"{type(failed[0]).__name__}: {failed[0]}"
        if secret:
            text = text.replace(secret, "***")
        raise KeyringUnavailable(f"{title} refused: {text}") from None
    if not done:
        raise KeyringUnavailable(
            f"{title} did not answer in {KEYRING_TIMEOUT:.0f} s: it may be locked, or asking "
            "for your permission in a window of its own"
        )
    return done[0]


def service_name(ref: str, root: Path) -> str:
    """The name of an entry, as the keyring shows it to the user.

    One name for each credential: the Windows keyring renames entries that share one. A
    credentials folder of its own (``MARUVAN_CREDENTIALS_DIR``) has entries of its own.
    """
    usual = platformdirs.user_data_path("maruvan", appauthor=False) / "credentials"
    where = "" if root == usual else f" ({root})"
    return f"{SERVICE}/{ref}{where}"


def save(ref: str, root: Path, secret: str) -> dict[str, Any]:
    """Keep ``secret`` in the keyring; the reference to it, for the metadata of ``ref``."""
    reader, writer = _backend()
    title = _title(writer)
    service = service_name(ref, root)
    _wait(title, lambda: writer.set_password(service, ACCOUNT, secret), secret)
    if _wait(title, lambda: reader.get_password(service, ACCOUNT), secret) != secret:
        raise KeyringUnavailable(f"{title} did not keep the secret of {ref}")
    return {"store": STORE, "service": service, "account": ACCOUNT, "saved_at": utc_now()}


def stored(info: dict[str, Any]) -> dict[str, Any] | None:
    """The reference to the keyring in the metadata of a credential, if its secret is there."""
    secret = info.get("secret")
    if isinstance(secret, dict) and secret.get("store") == STORE and secret.get("service"):
        return secret
    return None


def read(info: dict[str, Any]) -> str | None:
    """The secret the metadata points to; ``None`` when it was never saved or is gone."""
    found = stored(info)
    if found is None:
        return None
    reader, writer = _backend()
    service, account = str(found["service"]), str(found.get("account") or ACCOUNT)
    return _wait(_title(writer), lambda: reader.get_password(service, account))


def forget(info: dict[str, Any]) -> None:
    """Delete the entry the metadata points to; one that is gone already is fine."""
    found = stored(info)
    if found is None:
        return
    reader, writer = _backend()
    title = _title(writer)
    service, account = str(found["service"]), str(found.get("account") or ACCOUNT)
    try:
        _wait(title, lambda: reader.delete_password(service, account))
    except KeyringUnavailable:
        # "not found" is an error of its own in every backend: look instead of guessing
        if _wait(title, lambda: reader.get_password(service, account)) is not None:
            raise


__all__ = ["KeyringUnavailable", "forget", "keyring_name", "read", "save", "stored"]
