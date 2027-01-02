"""The settings file of the user: ``~/.config/maruvan/config.yaml`` (spec 12.1).

``$XDG_CONFIG_HOME`` moves it, on Windows it is ``%APPDATA%\\maruvan\\config.yaml``, and
``MARUVAN_CONFIG`` names another file. ``storage`` is the root folder of the storage
(FR-STO-14), ``language`` (``ru`` or ``en``) and ``theme`` (``system``, ``light`` or ``dark``)
are what the user chose in the interface (FR-UI-06, FR-UI-07), and ``bandwidth`` is how fast all
captures may download together (FR-NET-07, :mod:`.bandwidth`). A file that cannot be read, or
that has an unknown setting, stops the command: a typo must not send captures to another
folder.
"""

from __future__ import annotations

import json
import os
import re
import sys
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import platformdirs
from ruamel.yaml import YAML
from ruamel.yaml.error import YAMLError

from .errors import MaruvanError, UsageError
from .languages import LANGUAGES

SETTINGS_ENV = "MARUVAN_CONFIG"
INTERFACE: dict[str, tuple[str, ...]] = {
    "language": LANGUAGES,
    "theme": ("system", "light", "dark"),
}
"""The settings of the interface and their values."""
KNOWN = ("storage", "bandwidth", *INTERFACE)


def settings_path() -> Path:
    override = os.environ.get(SETTINGS_ENV)
    if override:
        return Path(override).expanduser()
    if sys.platform == "win32":
        base = platformdirs.user_config_path("maruvan", appauthor=False, roaming=True)
        return base / "config.yaml"
    xdg = Path(os.environ.get("XDG_CONFIG_HOME") or "~/.config").expanduser()
    if not xdg.is_absolute():  # the XDG specification: ignore a relative path
        xdg = Path("~/.config").expanduser()
    return xdg / "maruvan" / "config.yaml"


def read_settings() -> dict[str, Any]:
    """The settings, empty without a file."""
    path = settings_path()
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return {}
    except (OSError, UnicodeDecodeError) as exc:
        raise UsageError(f"cannot read the settings file {path}: {exc}") from None
    return _parse(text, path)


def storage_setting() -> Path | None:
    """The storage root of the settings file, or None when it names none."""
    value = read_settings().get("storage")
    if value is None:
        return None
    path = Path(value).expanduser() if isinstance(value, str) and value else None
    if path is None or not path.is_absolute():
        raise UsageError(f"{settings_path()}: storage must be an absolute path, not {value!r}")
    return path


def set_storage_setting(root: Path | None) -> Path:
    """Write the storage root into the settings file, or take it out with None; the rest of
    the file stays as it is. Returns the path of the file."""
    return _change({"storage": None if root is None else str(root)})


def interface_settings() -> dict[str, str]:
    """What the user chose for the interface: ``language`` and ``theme``, each only if it is
    set to a value the interface knows."""
    settings = read_settings()
    return {key: settings[key] for key, values in INTERFACE.items() if settings.get(key) in values}


def set_interface_settings(chosen: Mapping[str, str]) -> Path:
    """Write ``language`` and ``theme`` into the settings file. Returns its path."""
    for key, value in chosen.items():
        if value not in INTERFACE.get(key, ()):
            raise UsageError(f"{key} cannot be {value!r}")
    return _change(chosen)


def _change(values: Mapping[str, str | None]) -> Path:
    """Write settings into the file; None takes one out. The rest stays as it is."""
    path = settings_path()
    read_settings()  # a file that cannot be read is not changed
    try:
        # a settings file kept elsewhere through a link stays a link
        path = path.resolve()
        text = path.read_text(encoding="utf-8") if path.exists() else ""
        for key, value in values.items():
            text = _with(text, key, value)
        written = _parse(text, path)
        for key, value in values.items():
            if written.get(key) != value:
                raise UsageError(f"cannot change {key} in {path}: edit the file by hand")
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_name(path.name + ".tmp")
        temporary.write_text(text, encoding="utf-8")
        os.replace(temporary, path)
    except OSError as exc:
        raise MaruvanError(f"cannot write the settings file {path}: {exc}") from None
    return path


def _with(text: str, key: str, value: str | None) -> str:
    old = re.compile(rf"^{key}[ \t]*:.*(?:\n|\Z)", re.MULTILINE)
    if value is None:
        return old.sub("", text)
    # a JSON string is a YAML string too, whatever the value has in it
    line = f"{key}: {json.dumps(value, ensure_ascii=False)}\n"
    if old.search(text):
        return old.sub(lambda _: line, text, count=1)
    if text and not text.endswith("\n"):
        text += "\n"
    return text + line


def _parse(text: str, path: Path) -> dict[str, Any]:
    try:
        data = YAML(typ="safe").load(text)
    except YAMLError as exc:
        raise UsageError(f"the settings file {path} is not valid YAML: {exc}") from None
    if data is None:
        return {}
    if not isinstance(data, dict):
        raise UsageError(f"the settings file {path} must have settings such as `storage: DIR`")
    unknown = sorted(str(key) for key in data if key not in KNOWN)
    if unknown:
        raise UsageError(
            f"the settings file {path} has unknown settings: {', '.join(unknown)}; "
            f"known: {', '.join(KNOWN)}"
        )
    return data
