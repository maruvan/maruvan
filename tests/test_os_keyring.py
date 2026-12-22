"""Secrets in the keyring of the operating system (FR-AUTH-02, FR-CLI-07, ADR-0034)."""

from __future__ import annotations

import json
import subprocess
import sys
import threading
from pathlib import Path
from typing import Any

import keyring
import platformdirs
import pytest
import trustme
from cryptography.hazmat.primitives import serialization
from keyring.backend import KeyringBackend
from typer.testing import CliRunner

import maruvan_cli.app as cli_app
from keyring_fixture import FileKeyring
from maruvan_core import secretstore
from maruvan_core.credentials import (
    CREDENTIALS_ENV,
    AppPassword,
    Credentials,
    CredentialStore,
)
from maruvan_core.errors import AccessDenied, UsageError

SECRET = "editor:abcd efgh:1234"
KEY = "AIzaKeyringTestKey"
PASSPHRASE = "correct horse battery"
BLOG = "app_password:blog"
ADD_BLOG = ("add", "app_password", "--label", "blog", "--host", "blog.example.org")


@pytest.fixture
def root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    folder = tmp_path / "credentials"
    monkeypatch.setenv(CREDENTIALS_ENV, str(folder))
    monkeypatch.delenv("MARUVAN_CRED_BLOG", raising=False)
    return folder


@pytest.fixture
def store(root: Path) -> CredentialStore:
    return CredentialStore()


@pytest.fixture
def terminal(monkeypatch: pytest.MonkeyPatch) -> None:
    """A person types the answers."""
    monkeypatch.setattr(cli_app, "_interactive", lambda: True)


def login(store: CredentialStore, host: str = "blog.example.org") -> AppPassword:
    return Credentials((BLOG,), store, target_host=host).app_password(BLOG)


def cli(*args: str, typed: str | None = None) -> Any:
    result = CliRunner().invoke(cli_app.app, ["auth", *args], input=typed)
    for secret in ("abcd efgh", KEY, PASSPHRASE):
        assert secret not in result.output, "a secret must never be printed"
    return result


def files_of(folder: Path) -> str:
    return "\n".join(p.read_text(encoding="utf-8") for p in folder.rglob("*") if p.is_file())


# --- the store ------------------------------------------------------------------------------


def test_fr_auth_02_the_folder_has_a_reference_only(
    store: CredentialStore, root: Path, os_keyring: FileKeyring, monkeypatch: pytest.MonkeyPatch
) -> None:
    binding = store.bind_secret("app_password", "blog", ["blog.example.org"], secret=SECRET)
    assert list(os_keyring.entries().values()) == [SECRET]
    assert "abcd" not in files_of(root)
    described = binding.describe()
    assert described["secret_in"] == "keyring" and described["saved_at"]
    assert "abcd" not in json.dumps(described)
    found = login(store)
    assert (found.login, found.password) == ("editor", "abcd efgh:1234")

    # the environment of a run wins (FR-CLI-07); an empty variable is not a secret
    monkeypatch.setenv("MARUVAN_CRED_BLOG", "other:from-the-environment")
    reads = os_keyring.reads
    assert login(store).login == "other" and os_keyring.reads == reads
    monkeypatch.setenv("MARUVAN_CRED_BLOG", " ")
    assert login(store).login == "editor"


def test_fr_auth_11_the_keyring_is_not_asked_for_another_site(
    store: CredentialStore, os_keyring: FileKeyring
) -> None:
    store.bind_secret("app_password", "blog", ["blog.example.org"], secret=SECRET)
    reads = os_keyring.reads
    with pytest.raises(AccessDenied, match="only for"):
        login(store, "evil.test")
    with pytest.raises(UsageError, match="not listed"):
        Credentials((), store, target_host="blog.example.org").app_password(BLOG)
    assert os_keyring.reads == reads


def test_fr_auth_02_a_kept_secret_does_not_follow_to_a_new_site(
    store: CredentialStore, os_keyring: FileKeyring
) -> None:
    """Whoever can run the command could otherwise send the secret to a site of their own."""
    store.bind_secret("app_password", "blog", ["blog.example.org", "*.example.net"], secret=SECRET)
    for host in ("evil.test", "example.net", "*.example.org", "a.blog.example.org"):
        with pytest.raises(UsageError, match="your own terminal"):
            store.bind_secret("app_password", "blog", [host], replace=True)
    assert store.secret("app_password", "blog").hosts == ["*.example.net", "blog.example.org"]
    # fewer sites, or a part of them, are fine
    store.bind_secret("app_password", "blog", ["a.example.net", "*.b.example.net"], replace=True)
    assert login(store, "a.example.net").login == "editor"
    # the user, asked in person, said yes
    store.bind_secret("app_password", "blog", ["blog.example.com"], replace=True, keep_secret=True)
    assert login(store, "blog.example.com").login == "editor"
    # another secret goes where its owner says
    store.bind_secret("app_password", "blog", ["new.test"], replace=True, secret="a:b")
    assert login(store, "new.test") == AppPassword("blog", "a", "b")
    assert len(os_keyring.entries()) == 1


def test_fr_auth_02_forget(store: CredentialStore, os_keyring: FileKeyring) -> None:
    store.bind_secret("app_password", "blog", ["blog.example.org"], secret=SECRET)
    store.bind_secret(
        "app_password", "blog", ["blog.example.org"], replace=True, forget_secret=True
    )
    assert os_keyring.entries() == {}
    assert store.secret("app_password", "blog").describe()["secret_in"] == "environment"
    with pytest.raises(AccessDenied, match="maruvan auth add app_password --label blog --host"):
        login(store)
    store.bind_secret("app_password", "blog", ["*.example.org"], replace=True)
    with pytest.raises(AccessDenied, match=r"--host '\*\.example\.org' --replace"):  # zsh
        login(store)
    store.bind_secret("app_password", "blog", ["blog.example.org"], replace=True, secret=SECRET)
    assert store.remove_secret("app_password", "blog") and os_keyring.entries() == {}
    assert store.secrets() == []


def test_fr_auth_02_an_entry_deleted_elsewhere(
    store: CredentialStore, os_keyring: FileKeyring
) -> None:
    store.bind_secret("app_password", "blog", ["blog.example.org"], secret=SECRET)
    os_keyring.path.unlink()
    with pytest.raises(AccessDenied, match="no longer in the OS keyring"):
        login(store)
    assert store.remove_secret("app_password", "blog")  # nothing to delete there is fine


def test_fr_auth_02_a_locked_keyring(
    store: CredentialStore, os_keyring: FileKeyring, monkeypatch: pytest.MonkeyPatch
) -> None:
    store.bind_secret("app_password", "blog", ["blog.example.org"], secret=SECRET)
    os_keyring.locked = True
    with pytest.raises(AccessDenied, match=r"locked.*set MARUVAN_CRED_BLOG"):
        login(store)
    with pytest.raises(AccessDenied, match="nothing was changed"):
        store.remove_secret("app_password", "blog")
    assert store.secret("app_password", "blog").exists()
    with pytest.raises(AccessDenied, match="locked"):
        store.bind_secret("api_key", "drive", ["www.googleapis.com"], secret=KEY)
    assert not store.secret("api_key", "drive").exists()
    monkeypatch.setenv("MARUVAN_CRED_BLOG", "other:way")
    assert login(store).login == "other"


@pytest.mark.parametrize(
    ("kind", "secret"),
    [("app_password", "no-colon"), ("app_password", "a:"), ("app_password", "a:b\nc"),
     ("api_key", ""), ("api_key", "two words")],
)  # fmt: skip
def test_fr_auth_02_a_wrong_secret_is_not_saved(
    store: CredentialStore, os_keyring: FileKeyring, kind: str, secret: str
) -> None:
    with pytest.raises(UsageError) as error:
        store.bind_secret(kind, "x", ["a.example.org"], secret=secret)
    assert not secret or secret not in str(error.value)
    assert os_keyring.entries() == {} and not store.secret(kind, "x").exists()


def test_fr_auth_02_names_of_the_entries(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The keyring shows them to the user; another credentials folder has its own."""
    monkeypatch.setattr(platformdirs, "user_data_path", lambda *a, **k: tmp_path)
    usual = secretstore.service_name(BLOG, tmp_path / "credentials")
    assert usual == "maruvan/app_password:blog"
    assert secretstore.service_name(BLOG, tmp_path / "other") == f"{usual} ({tmp_path / 'other'})"


# --- the backends of the library --------------------------------------------------------------


class PlainFile(KeyringBackend):
    """Such as the plain text file of keyrings.alt: the library does not recommend it."""

    priority = 0.5  # type: ignore[assignment]

    def get_password(self, service: str, username: str) -> str | None:
        return None

    def set_password(self, service: str, username: str, password: str) -> None:
        raise AssertionError("a secret must not go to a plain file")

    def delete_password(self, service: str, username: str) -> None: ...


class Odd(FileKeyring):
    def __init__(self, error: Exception | None = None) -> None:
        super().__init__()
        self.error = error

    def set_password(self, service: str, username: str, password: str) -> None:
        if self.error:
            raise self.error


def test_fr_auth_02_no_keyring_of_the_system(store: CredentialStore) -> None:
    for backend in (None, PlainFile()):
        if backend:
            keyring.set_keyring(backend)
        with pytest.raises(secretstore.KeyringUnavailable, match="no OS keyring"):
            secretstore.keyring_name()
        with pytest.raises(AccessDenied):
            store.bind_secret("app_password", "blog", ["blog.example.org"], secret=SECRET)
        assert not store.secret("app_password", "blog").exists()


def test_fr_auth_02_errors_of_a_backend_hide_the_secret(
    store: CredentialStore, os_keyring: FileKeyring
) -> None:
    keyring.set_keyring(Odd(OSError(f"cannot write {SECRET}")))
    with pytest.raises(AccessDenied, match=r"OSError: cannot write \*\*\*"):
        store.bind_secret("app_password", "blog", ["blog.example.org"], secret=SECRET)
    keyring.set_keyring(Odd())  # says yes and keeps nothing
    with pytest.raises(AccessDenied, match="did not keep"):
        store.bind_secret("app_password", "blog", ["blog.example.org"], secret=SECRET)


def test_fr_auth_02_a_keyring_that_waits_for_the_user(
    store: CredentialStore, os_keyring: FileKeyring, monkeypatch: pytest.MonkeyPatch
) -> None:
    store.bind_secret("app_password", "blog", ["blog.example.org"], secret=SECRET)
    answer = threading.Event()
    monkeypatch.setattr(secretstore, "KEYRING_TIMEOUT", 0.05)
    monkeypatch.setattr(os_keyring, "_check", lambda: answer.wait(10))
    with pytest.raises(AccessDenied, match="did not answer"):
        login(store)
    answer.set()


# --- the command ------------------------------------------------------------------------------


def test_fr_auth_02_the_secret_is_typed_at_the_terminal(
    store: CredentialStore, os_keyring: FileKeyring, terminal: None
) -> None:
    added = cli(*ADD_BLOG, typed="editor\nabcd efgh:1234\n")
    assert added.exit_code == 0, added.output
    assert "it is in the OS keyring" in added.stderr
    assert added.stdout.endswith(f"saved: {BLOG}\n")  # the runner echoes the login before it
    assert login(store).password == "abcd efgh:1234"
    assert "secret in the OS keyring" in cli("list").stdout

    # Enter keeps it, for a new site too: the question names the site
    moved = cli(
        "add", "app_password", "--label", "blog", "--host", "new.example.org", "--replace",
        typed="\n",
    )  # fmt: skip
    assert moved.exit_code == 0 and "lets runs send it to new.example.org" in moved.stderr
    assert login(store, "new.example.org").login == "editor"

    key = cli("add", "api_key", "--label", "drive", "--host", "www.googleapis.com", typed=KEY)
    assert key.exit_code == 0 and KEY in os_keyring.entries().values()

    gone = cli("logout", BLOG)
    assert gone.exit_code == 0 and list(os_keyring.entries().values()) == [KEY]


def test_fr_auth_02_enter_saves_the_sites_only(
    store: CredentialStore, os_keyring: FileKeyring, terminal: None
) -> None:
    added = cli(*ADD_BLOG, typed="\n")
    assert added.exit_code == 0 and "set MARUVAN_CRED_BLOG to LOGIN:PASSWORD" in added.stderr
    assert os_keyring.entries() == {} and store.secret("app_password", "blog").exists()
    assert cli(*ADD_BLOG, typed="editor\nx\n").exit_code == 6  # refused before the question
    odd = cli(*ADD_BLOG, "--replace", typed="editor:whole\n")
    assert odd.exit_code == 2 and "no colon" in odd.stderr


def test_fr_auth_02_nobody_is_asked_without_a_keyring(
    store: CredentialStore, terminal: None
) -> None:
    added = cli(*ADD_BLOG)
    assert added.exit_code == 0 and "no OS keyring" in added.stderr
    assert "Login" not in added.stderr
    refused = cli(*ADD_BLOG, "--replace", "--secret-stdin", typed=SECRET)
    assert refused.exit_code == 4 and "no OS keyring" in refused.stderr


def test_fr_auth_02_without_a_terminal(
    store: CredentialStore, os_keyring: FileKeyring, monkeypatch: pytest.MonkeyPatch
) -> None:
    added = cli(*ADD_BLOG, "--json")
    assert added.exit_code == 0 and json.loads(added.stdout)["secret_in"] == "environment"
    monkeypatch.setenv("MARUVAN_CRED_BLOG", "x:y")
    piped = cli(*ADD_BLOG, "--replace", "--secret-stdin", typed=SECRET + "\n")
    assert piped.exit_code == 0 and "wins over it" in piped.stderr
    assert list(os_keyring.entries().values()) == [SECRET]
    listed = json.loads(cli("list", "--json").stdout)
    assert listed[0]["secret_in"] == "keyring"

    moved = cli("add", "app_password", "--label", "blog", "--host", "evil.test", "--replace")
    assert moved.exit_code == 2 and "your own terminal" in moved.stderr
    for wrong in ("", "\n", "a:b\nc:d\n"):
        assert cli(*ADD_BLOG, "--replace", "--secret-stdin", typed=wrong).exit_code == 2
    assert cli(*ADD_BLOG, "--replace", "--secret-stdin", "--no-keyring").exit_code == 2
    assert list(os_keyring.entries().values()) == [SECRET]
    assert cli(*ADD_BLOG, "--replace", "--no-keyring").exit_code == 0
    assert os_keyring.entries() == {}


def test_fr_auth_02_other_processes_read_it(
    store: CredentialStore, os_keyring: FileKeyring
) -> None:
    """A worker or the MCP server starts captures in processes of their own."""
    added = subprocess.run(
        [sys.executable, "-m", "maruvan_cli", "auth", *ADD_BLOG, "--secret-stdin", "--json"],
        input=SECRET, capture_output=True, text=True, check=False,
    )  # fmt: skip
    assert added.returncode == 0, added.stderr
    assert "abcd" not in added.stdout + added.stderr
    assert login(store).login == "editor"


# --- the passphrase of a certificate key --------------------------------------------------------


@pytest.fixture(scope="module")
def certificate(tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, Path]:
    folder = tmp_path_factory.mktemp("certificate")
    issued = trustme.CA().issue_cert("archive@example.org")
    cert, key = folder / "cert.pem", folder / "key.pem"
    cert.write_bytes(b"".join(blob.bytes() for blob in issued.cert_chain_pems))
    loaded = serialization.load_pem_private_key(issued.private_key_pem.bytes(), password=None)
    key.write_bytes(
        loaded.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.BestAvailableEncryption(PASSPHRASE.encode()),
        )
    )
    return cert, key


def test_fr_auth_02_passphrase_of_a_certificate_key(
    store: CredentialStore,
    root: Path,
    os_keyring: FileKeyring,
    certificate: tuple[Path, Path],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cert, key = certificate
    monkeypatch.delenv("MARUVAN_CRED_PORTAL", raising=False)
    add = (
        "add", "client_cert", "--label", "portal", "--cert", str(cert), "--key", str(key),
        "--host", "portal.example.org",
    )  # fmt: skip
    assert cli(*add).exit_code == 2  # nobody to ask
    wrong = cli(*add, "--secret-stdin", typed="wrong")
    assert wrong.exit_code == 2 and os_keyring.entries() == {}
    assert store.client_certs() == []

    added = cli(*add, "--secret-stdin", "--json", typed=PASSPHRASE)
    assert added.exit_code == 0, added.output
    assert json.loads(added.stdout)["passphrase_in"] == "keyring"
    assert PASSPHRASE not in files_of(root)
    portal = store.client_cert("portal")
    assert portal.password() == PASSPHRASE
    monkeypatch.setenv("MARUVAN_CRED_PORTAL", "from the environment")
    assert portal.password() == "from the environment"

    # replaced with the passphrase in the environment: the old one does not stay behind
    monkeypatch.setenv("MARUVAN_CRED_PORTAL", PASSPHRASE)
    assert cli(*add, "--replace").exit_code == 0 and os_keyring.entries() == {}
    assert portal.describe()["passphrase_in"] == "environment"
    monkeypatch.delenv("MARUVAN_CRED_PORTAL")
    with pytest.raises(UsageError, match="MARUVAN_CRED_PORTAL"):
        portal.password()
    assert cli(*add, "--replace", "--secret-stdin", typed=PASSPHRASE).exit_code == 0
    assert len(os_keyring.entries()) == 1
    assert cli("logout", "client_cert:portal").exit_code == 0
    assert os_keyring.entries() == {}
