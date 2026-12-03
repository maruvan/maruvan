"""Fake external tools for tests of the tool adapter (``maruvan_core.tools``).

Each fake is a Python script with a shebang to the test interpreter. It behaves by its
first argument, so one script covers success, failures, progress, signals and growth.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

FAKE_TOOL = """\
import json, os, signal, sys, time

args = sys.argv[1:]
if args in (["--version"], ["version"]):
    print(os.environ.get("FAKE_TOOL_VERSION_LINE", "faketool 1.2.3"))
    sys.exit(0)
mode = args[0] if args else "ok"


def event(**fields):
    print(json.dumps({"ts": "2026-12-03T10:00:00Z", **fields}), file=sys.stderr, flush=True)


if mode == "ok":
    # native output into the working folder: data/raw/<tool>/ by default
    with open("native.jsonl", "w") as fh:
        fh.write(json.dumps({"id": 1}) + "\\n")
    event(event="progress", phase="posts", done=1, total=2, bytes=10,
          current="https://example.org/wp-json/?api_key=s3cr3t", level="info")
    event(event="warning", message="route /wp/v2/users is closed", level="warning")
    event(event="wait", seconds=1.5, message="429 from the server", level="info")
    print("plain line with " + " ".join(args[1:]), flush=True)
    print("cwd " + os.getcwd(), flush=True)
    print("no newline at the end", end="", flush=True)
    event(event="finished", status="complete", exit_code=0)
    sys.exit(int(os.environ.get("FAKE_TOOL_EXIT", "0")))
if mode == "fail":
    print("Error: something broke", file=sys.stderr)
    sys.exit(int(args[1]))
if mode == "env":
    names = ["HTTP_PROXY", "HTTPS_PROXY", "REQUESTS_CA_BUNDLE", "MARUVAN_CRED_WORK", "EXTRA"]
    print(json.dumps({name: os.environ.get(name) for name in names}))
    sys.exit(0)
if mode in ("sleep", "stubborn"):
    marker = args[1]
    if mode == "sleep":
        def stop(signum, frame):
            with open(marker, "a") as fh:
                fh.write("terminated\\n")
            sys.exit(143)
        signal.signal(signal.SIGTERM, stop)
    else:
        signal.signal(signal.SIGTERM, signal.SIG_IGN)
    with open(marker, "a") as fh:
        fh.write("started\\n")
    while True:
        time.sleep(0.05)
if mode == "grow":
    for n in range(int(args[1])):
        with open(f"file-{n}.bin", "wb") as fh:
            fh.write(b"x" * 100)
        time.sleep(0.1)
    sys.exit(0)
if mode == "long-line":
    sys.stdout.write("y" * (3 * 1024 * 1024) + "\\nshort\\n")
    sys.exit(0)
print(f"unknown mode {mode}", file=sys.stderr)
sys.exit(2)
"""


def install_tool(directory: Path, name: str = "faketool") -> Path:
    """The fake tool as ``directory/name``; returns the script."""
    directory.mkdir(parents=True, exist_ok=True)
    script = directory / name
    script.write_text(f"#!{sys.executable}\n{FAKE_TOOL}", encoding="utf-8")
    script.chmod(0o755)
    return script


def install_managed(
    root: Path, name: str, version: str, *, distribution: str | None = None
) -> Path:
    """The fake tool in the managed layout ``root/name/version/bin/name``.

    With ``distribution`` the environment also gets ``<dist>-<version>.dist-info``, as
    ``uv tool install`` would leave it, so the version is read without running the tool.
    """
    env = root / name / version
    script = install_tool(env / "bin", name)
    if distribution is not None:
        python = f"python{sys.version_info.major}.{sys.version_info.minor}"
        info = env / "lib" / python / "site-packages" / f"{distribution}-{version}.dist-info"
        info.mkdir(parents=True)
        (info / "METADATA").write_text(f"Name: {distribution}\nVersion: {version}\n")
    return script


def path_without(*names: str) -> str:
    """``PATH`` without the folders that hold any of ``names``."""
    keep = []
    for folder in os.environ.get("PATH", "").split(os.pathsep):
        if folder and not any((Path(folder) / name).exists() for name in names):
            keep.append(folder)
    return os.pathsep.join(keep)
