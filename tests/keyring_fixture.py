"""A keyring for tests: a JSON file named by an environment variable, so that the processes a
test starts share it. Not the keyring of the user, ever."""

from __future__ import annotations

import json
import os
from pathlib import Path

from keyring.backend import KeyringBackend
from keyring.errors import KeyringLocked, PasswordDeleteError

KEYRING_FILE_ENV = "MARUVAN_TEST_KEYRING"


class FileKeyring(KeyringBackend):
    priority = 5  # type: ignore[assignment]

    def __init__(self) -> None:
        super().__init__()
        self.locked = False
        self.reads = 0

    @property
    def path(self) -> Path:
        return Path(os.environ[KEYRING_FILE_ENV])

    def entries(self) -> dict[str, str]:
        """``service: secret``: the account is the same everywhere."""
        if not self.path.exists():
            return {}
        data = json.loads(self.path.read_text(encoding="utf-8"))
        return {service: secret for service, _, secret in data}

    def _check(self) -> None:
        if self.locked:
            raise KeyringLocked("the keyring is locked")

    def _load(self) -> dict[tuple[str, str], str]:
        self._check()
        if not self.path.exists():
            return {}
        data = json.loads(self.path.read_text(encoding="utf-8"))
        return {(service, account): secret for service, account, secret in data}

    def _save(self, entries: dict[tuple[str, str], str]) -> None:
        data = [[service, account, secret] for (service, account), secret in entries.items()]
        self.path.write_text(json.dumps(data), encoding="utf-8")

    def get_password(self, service: str, username: str) -> str | None:
        self.reads += 1
        return self._load().get((service, username))

    def set_password(self, service: str, username: str, password: str) -> None:
        self._save({**self._load(), (service, username): password})

    def delete_password(self, service: str, username: str) -> None:
        entries = self._load()
        if (service, username) not in entries:
            raise PasswordDeleteError("not found")
        del entries[(service, username)]
        self._save(entries)
