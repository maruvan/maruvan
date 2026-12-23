"""Put a release of ReplayWeb.page into the `maruvan-replay` package (ADR-0038).

ReplayWeb.page is under AGPL-3.0-or-later. Its files are shipped as they are, in a package of
their own, and are never changed or imported. The script takes them from the npm archive of a
release, which a person has downloaded, and writes `replaywebpage.json`: the versions, where
the source of exactly these versions is, and the checksums that tests/test_packaging.py checks.

    npm view replaywebpage@2.5.8 dist.tarball dist.integrity gitHead
    npm view @webrecorder/wabac@2.28.3 gitHead
    uv run python scripts/vendor_replay.py replaywebpage-2.5.8.tgz --integrity sha512-… \\
        --commit 2aa0a4a… --wabac-commit 109e67f…
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import re
import sys
import tarfile
from pathlib import Path

TARGET = Path(__file__).resolve().parent.parent / "packages/maruvan-replay/src/maruvan_replay"
FILES = ("ui.js", "sw.js", "LICENSE")
"""The page, its service worker (wabac.js) and their license. The rest of the archive is the
desktop app, type declarations, an ad block list and the source."""
LICENSE = "AGPL-3.0-or-later"


def main() -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("archive", type=Path)
    parser.add_argument("--integrity", required=True, help="dist.integrity of the npm registry")
    parser.add_argument("--commit", required=True, help="gitHead of replaywebpage")
    parser.add_argument("--wabac-commit", required=True, help="gitHead of @webrecorder/wabac")
    args = parser.parse_args()

    digest = base64.b64encode(hashlib.sha512(args.archive.read_bytes()).digest()).decode()
    if f"sha512-{digest}" != args.integrity:
        print(f"{args.archive}: sha512-{digest} is not {args.integrity}", file=sys.stderr)
        return 1
    contents: dict[str, bytes] = {}
    with tarfile.open(args.archive) as archive:
        for name in (*FILES, "package.json"):
            member = archive.extractfile(f"package/{name}")
            assert member is not None, name
            contents[name] = member.read()
    package = json.loads(contents.pop("package.json"))
    wabac = re.search(rb"wabac\.js (\d+\.\d+\.\d+)", contents["sw.js"][:300])
    if package["license"] != LICENSE or wabac is None:
        print("the license or the version of wabac.js is not the expected one", file=sys.stderr)
        return 1

    def source(repository: str, version: str, commit: str) -> dict[str, str]:
        url = f"https://github.com/webrecorder/{repository}"
        return {"version": version, "license": LICENSE, "source": f"{url}/tree/{commit}"}

    about = {
        "name": "ReplayWeb.page",
        **source("replayweb.page", package["version"], args.commit),
        "wabac.js": source("wabac.js", wabac.group(1).decode(), args.wabac_commit),
        "npm": {
            "tarball": "https://registry.npmjs.org/replaywebpage/-/"
            f"replaywebpage-{package['version']}.tgz",
            "integrity": args.integrity,
        },
        "sha256": {name: hashlib.sha256(data).hexdigest() for name, data in contents.items()},
    }
    TARGET.mkdir(parents=True, exist_ok=True)
    for name, data in contents.items():
        (TARGET / name).write_bytes(data)
    (TARGET / "replaywebpage.json").write_text(json.dumps(about, indent=2) + "\n", encoding="utf-8")
    print(f"ReplayWeb.page {package['version']}, wabac.js {about['wabac.js']['version']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
