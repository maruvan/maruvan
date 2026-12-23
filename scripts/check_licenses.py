"""Check the licenses of the runtime dependencies against ADR-0001 (NFR-LIC-02, NFR-LIC-03).

The script walks the dependencies of the installed `maruvan` distribution with its extras
`browser`, `telegram`, `mcp` and `view`, reads the license of every package from its metadata
(License-Expression, then License, then the license classifiers), turns it into an SPDX
expression and checks it against the allow-list of ADR-0001. Environment markers are
evaluated for Linux, macOS and Windows and the supported Python versions, so the result
does not depend on the machine. The npm packages inside the built pages of the interface
(ADR-0040) are read from the `licenses.txt` that the build puts next to them. Run it in the
development environment:

    uv run python scripts/check_licenses.py

It exits with 1 when a license is not on the allow-list or cannot be read, or when
packages/maruvan-cli/THIRD_PARTY_LICENSES is out of date. With `--write` it writes that
file instead (names and licenses, no versions); tests/test_packaging.py runs the check.
"""

from __future__ import annotations

import argparse
import contextlib
import importlib.metadata
import itertools
import re
import sys
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from pathlib import Path

from packaging.markers import default_environment
from packaging.requirements import Requirement
from packaging.utils import NormalizedName, canonicalize_name

ROOT = Path(__file__).resolve().parent.parent
OUTPUT = ROOT / "packages" / "maruvan-cli" / "THIRD_PARTY_LICENSES"
PAGES = ROOT / "packages" / "maruvan-cli" / "src" / "maruvan_cli" / "serve" / "ui"
ROOT_DISTRIBUTION = "maruvan"
EXTRAS = ("browser", "telegram", "mcp", "view")
OWN = frozenset({"maruvan", "maruvan-core", "maruvan-schemas", "maruvan-strategies"})

# ADR-0001, decision 3: licenses of dependencies imported or linked by Maruvan code;
# MIT-0 added by ADR-0028 (cffi, a dependency of the MCP SDK).
ALLOWED = frozenset(
    {
        "MIT",
        "MIT-0",
        "BSD-2-Clause",
        "BSD-3-Clause",
        "Apache-2.0",
        "ISC",
        "PSF-2.0",
        "Zlib",
        "BSL-1.0",
        "Unlicense",
        "CC0-1.0",
        "MPL-2.0",
    }
)

# ADR-0001, decision 5, and ADR-0038: components under the AGPL that Maruvan ships unmodified
# in a package of their own and does not import. A component is allowed by name, with this
# license; its license, its source and its checksums are checked by tests/test_packaging.py.
COMPONENTS: dict[str, str] = {"maruvan-replay": "AGPL-3.0-or-later"}

# Licenses checked by hand, used before the metadata: packages whose metadata is ambiguous
# ("BSD License") and packages not installed on every platform. The dependencies of a
# package that is not installed here are read from REQUIREMENTS.
OVERRIDES: dict[str, str] = {
    "colorama": "BSD-3-Clause",  # typer needs it on Windows only
    "jeepney": "MIT",  # keyring needs it on Linux only
    "pywin32": "PSF-2.0",  # the MCP SDK needs it on Windows only
    "pywin32-ctypes": "BSD-3-Clause",  # keyring needs it on Windows only
    "secretstorage": "BSD-3-Clause",  # keyring needs it on Linux only
}

# Dependencies of the packages above that have any, for the platforms without them.
REQUIREMENTS: dict[str, tuple[str, ...]] = {
    "secretstorage": ("cryptography>=2.0", "jeepney>=0.6"),
}

# Values of the License field that are not SPDX identifiers, lower case.
LICENSE_NAMES: dict[str, str] = {
    "apache 2.0": "Apache-2.0",
    "apache license 2.0": "Apache-2.0",
    "apache license, version 2.0": "Apache-2.0",
    "apache software license": "Apache-2.0",
    "isc license": "ISC",
    "isc license (iscl)": "ISC",
    "mit license": "MIT",
    "the mit license": "MIT",
    "mozilla public license 2.0 (mpl 2.0)": "MPL-2.0",
    "new bsd license": "BSD-3-Clause",
    "bsd 3-clause license": "BSD-3-Clause",
    "3-clause bsd license": "BSD-3-Clause",
    "simplified bsd license": "BSD-2-Clause",
    "bsd 2-clause license": "BSD-2-Clause",
    "python software foundation license": "PSF-2.0",
    "the unlicense": "Unlicense",
}

# License classifiers (the part after "License :: OSI Approved :: " or "License :: ").
# "BSD License" is left out on purpose: it does not say which BSD license.
CLASSIFIERS: dict[str, str] = {
    "MIT License": "MIT",
    "Apache Software License": "Apache-2.0",
    "ISC License (ISCL)": "ISC",
    "Mozilla Public License 2.0 (MPL 2.0)": "MPL-2.0",
    "Python Software Foundation License": "PSF-2.0",
    "The Unlicense (Unlicense)": "Unlicense",
    "zlib/libpng License": "Zlib",
    "Boost Software License 1.0 (BSL-1.0)": "BSL-1.0",
    "CC0 1.0 Universal (CC0 1.0) Public Domain Dedication": "CC0-1.0",
}

# Platforms for environment markers: values of sys_platform, platform_system, os_name and
# the usual platform_machine values.
PLATFORMS: dict[str, tuple[dict[str, str], tuple[str, ...]]] = {
    "Linux": (
        {"sys_platform": "linux", "platform_system": "Linux", "os_name": "posix"},
        ("x86_64", "aarch64"),
    ),
    "macOS": (
        {"sys_platform": "darwin", "platform_system": "Darwin", "os_name": "posix"},
        ("x86_64", "arm64"),
    ),
    "Windows": (
        {"sys_platform": "win32", "platform_system": "Windows", "os_name": "nt"},
        ("AMD64", "ARM64"),
    ),
}
PYTHONS = ("3.12", "3.13", "3.14")

HEADER = """\
Third-party software used by Maruvan
====================================

Installing the maruvan package also installs the Python packages listed below; the
extras `browser`, `telegram`, `mcp` and `view` add the packages marked with their name. Each
package is distributed under its own license, named here as an SPDX expression; the license
texts come with the packages. Maruvan's own code is licensed under MIT OR Apache-2.0.

maruvan-replay holds ReplayWeb.page and wabac.js of Webrecorder, unmodified. Maruvan sends
these files to the browser and does not import them; the package has their license and names
the source of the exact versions.

The pages of `maruvan serve` contain the npm packages marked "pages"; their license texts are
in maruvan_cli/serve/ui/licenses.txt.

External programs that Maruvan runs as separate processes (readpst, wparc, ydiskarc) and
the browsers it drives are not part of the packages: users install them, each under its
own license.

Generated by scripts/check_licenses.py. Do not edit by hand.
"""

_TOKEN = re.compile(r"\s*(\(|\)|[A-Za-z0-9.+:-]+)")
_OPERATORS = frozenset({"AND", "OR", "WITH"})
_CANONICAL = {name.casefold(): name for name in [*ALLOWED, *LICENSE_NAMES.values()]}


class LicenseError(ValueError):
    """A license expression that cannot be parsed."""


def _tokens(expression: str) -> list[str]:
    tokens: list[str] = []
    position = 0
    text = expression.strip()
    while position < len(text):
        match = _TOKEN.match(text, position)
        if match is None:
            raise LicenseError(f"cannot parse license expression {expression!r}")
        token = match.group(1)
        tokens.append(token.upper() if token.upper() in _OPERATORS else token)
        position = match.end()
    if not tokens:
        raise LicenseError("empty license expression")
    return tokens


@dataclass
class _Parser:
    """Recursive descent over `expr := term (OR term)*`, `term := factor (AND factor)*`."""

    tokens: list[str]
    position: int = 0

    def peek(self) -> str | None:
        return self.tokens[self.position] if self.position < len(self.tokens) else None

    def take(self) -> str:
        token = self.peek()
        if token is None:
            raise LicenseError("license expression ends too early")
        self.position += 1
        return token

    def expression(self) -> tuple[str, bool]:
        text, allowed = self.term()
        parts, anyone = [text], allowed
        while self.peek() == "OR":
            self.take()
            text, allowed = self.term()
            parts.append(text)
            anyone = anyone or allowed
        return " OR ".join(parts), anyone

    def term(self) -> tuple[str, bool]:
        text, allowed = self.factor()
        parts, every = [text], allowed
        while self.peek() == "AND":
            self.take()
            text, allowed = self.factor()
            parts.append(text)
            every = every and allowed
        return " AND ".join(parts), every

    def factor(self) -> tuple[str, bool]:
        token = self.take()
        if token == "(":
            text, allowed = self.expression()
            if self.take() != ")":
                raise LicenseError("unbalanced parentheses in license expression")
            return f"({text})", allowed
        if token in _OPERATORS or token == ")":
            raise LicenseError(f"unexpected {token!r} in license expression")
        name = _CANONICAL.get(token.casefold(), token)
        # "MPL-2.0+" means this version or later; the allow-list names the base version.
        allowed = name.removesuffix("+") in ALLOWED
        if self.peek() == "WITH":
            self.take()
            exception = self.take()  # an exception only adds permissions
            return f"{name} WITH {exception}", allowed
        return name, allowed


def parse(expression: str) -> tuple[str, bool]:
    """Normalize an SPDX expression and tell whether the allow-list permits it."""
    parser = _Parser(_tokens(expression))
    text, allowed = parser.expression()
    if parser.peek() is not None:
        raise LicenseError(f"unexpected {parser.peek()!r} in license expression")
    return text, allowed


def is_allowed(expression: str) -> bool:
    return parse(expression)[1]


def _from_classifiers(classifiers: Iterable[str]) -> str | None:
    names: list[str] = []
    for classifier in classifiers:
        if not classifier.startswith("License ::"):
            continue
        short = classifier.removeprefix("License :: OSI Approved :: ").removeprefix("License :: ")
        spdx = CLASSIFIERS.get(short)
        if spdx is None:
            return None
        if spdx not in names:
            names.append(spdx)
    # several license classifiers mean the user may choose among them
    return " OR ".join(sorted(names)) if names else None


def license_of(name: str, metadata: importlib.metadata.PackageMetadata | None) -> str:
    """SPDX expression of a package from the overrides or its metadata."""
    if name in OVERRIDES:
        return OVERRIDES[name]
    if metadata is None:
        raise LicenseError("not installed in this environment; add it to OVERRIDES")
    expression = (metadata.get("License-Expression") or "").strip()
    if expression:
        return parse(expression)[0]
    text = (metadata.get("License") or "").strip()
    if text.startswith("License ::"):
        found = _from_classifiers([text])
        if found:
            return found
    elif text and "\n" not in text and len(text) < 80:
        mapped = LICENSE_NAMES.get(text.casefold())
        if mapped:
            return mapped
        # The free-text field is trusted only when it is a known SPDX expression: "BSD"
        # parses as an identifier but does not say which license it is.
        with contextlib.suppress(LicenseError):
            normalized, allowed = parse(text)
            if allowed:
                return normalized
    found = _from_classifiers(metadata.get_all("Classifier") or [])
    if found:
        return found
    raise LicenseError(
        f"cannot read the license (License: {text[:60]!r}); check it by hand and add it to "
        "OVERRIDES"
    )


def _environments(platform: str) -> list[dict[str, str]]:
    values, machines = PLATFORMS[platform]
    result = []
    for python, machine in itertools.product(PYTHONS, machines):
        environment = {key: str(value) for key, value in default_environment().items()}
        environment.update(values)
        environment.update(
            python_version=python,
            python_full_version=f"{python}.0",
            platform_machine=machine,
            implementation_name="cpython",
            platform_python_implementation="CPython",
        )
        result.append(environment)
    return result


def _metadata(name: str) -> importlib.metadata.PackageMetadata | None:
    try:
        return importlib.metadata.metadata(name)
    except importlib.metadata.PackageNotFoundError:
        return None


def _requirements(name: str) -> Iterator[Requirement]:
    lines: Iterable[str]
    try:
        lines = importlib.metadata.requires(name) or []
    except importlib.metadata.PackageNotFoundError:
        lines = REQUIREMENTS.get(name, ())
    for line in lines:
        yield Requirement(line)


def walk(extras: Iterable[str], environments: list[dict[str, str]]) -> set[NormalizedName]:
    """Names of the packages that `maruvan[extras]` needs in any of the environments."""
    wanted: dict[NormalizedName, frozenset[str]] = {}
    queue: list[tuple[str, frozenset[str]]] = [(ROOT_DISTRIBUTION, frozenset(extras))]
    while queue:
        name, requested = queue.pop()
        key = canonicalize_name(name)
        known = wanted.get(key)
        if known is not None and requested <= known:
            continue
        active = (known or frozenset()) | requested
        wanted[key] = active
        for requirement in _requirements(key):
            marker = requirement.marker
            needed = marker is None or any(
                marker.evaluate({**environment, "extra": extra})
                for environment in environments
                for extra in (active or {""})
            )
            if needed:
                queue.append((requirement.name, frozenset(requirement.extras)))
    return set(wanted)


@dataclass(frozen=True)
class Package:
    name: str
    license: str | None
    problem: str | None
    notes: tuple[str, ...]


def collect() -> list[Package]:
    """Every third-party package of the runtime closure with its license and notes."""
    base: dict[str, set[NormalizedName]] = {}
    extra: dict[tuple[str, str], set[NormalizedName]] = {}
    for platform in PLATFORMS:
        environments = _environments(platform)
        base[platform] = walk((), environments)
        for name in EXTRAS:
            extra[name, platform] = walk((name,), environments)
    everything = set().union(*base.values(), *extra.values()) - OWN
    packages = []
    for name in sorted(everything):
        in_base = any(name in names for names in base.values())
        notes = [] if in_base else [e for e in EXTRAS if any(name in extra[e, p] for p in base)]
        platforms = [
            p for p in PLATFORMS if name in base[p] or any(name in extra[e, p] for e in EXTRAS)
        ]
        if len(platforms) < len(PLATFORMS):
            notes.extend(platforms)
        try:
            expression = license_of(name, _metadata(name))
        except LicenseError as error:
            packages.append(Package(name, None, str(error), tuple(notes)))
            continue
        allowed = is_allowed(expression) or COMPONENTS.get(name) == expression
        problem = None if allowed else "not on the allow-list of ADR-0001"
        packages.append(Package(name, expression, problem, tuple(notes)))
    return packages


def bundled() -> list[Package]:
    """The npm packages that `npm run build` in ui/ put into the pages of the interface."""
    text = (PAGES / "licenses.txt").read_text(encoding="utf-8")
    found = re.findall(r"^(@?[\w./-]+) \d[\w.-]* \((.+)\)$", text, re.MULTILINE)
    packages = []
    for name, expression in sorted(found):
        problem = None if is_allowed(expression) else "not on the allow-list of ADR-0001"
        packages.append(Package(name, expression, problem, ("pages",)))
    return packages


def render(packages: list[Package]) -> str:
    width = max(len("Package"), *(len(p.name) for p in packages)) + 2
    license_width = max(len("License"), *(len(p.license or "") for p in packages)) + 2
    lines = [HEADER, f"{'Package':<{width}}{'License':<{license_width}}Needed for"]
    for package in packages:
        notes = ", ".join(package.notes)
        line = f"{package.name:<{width}}{package.license or '?':<{license_width}}{notes}"
        lines.append(line.rstrip())
    return "\n".join(lines) + "\n"


def main() -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("--write", action="store_true", help=f"write {OUTPUT.name}")
    args = parser.parse_args()
    if importlib.metadata.requires(ROOT_DISTRIBUTION) is None:
        print(f"{ROOT_DISTRIBUTION} is not installed: run `uv sync` first", file=sys.stderr)
        return 1
    packages = [*collect(), *bundled()]
    failed = False
    for package in packages:
        if package.problem:
            failed = True
            shown = package.license or "unknown license"
            print(f"{package.name}: {shown}: {package.problem}", file=sys.stderr)
    text = render(packages)
    relative = OUTPUT.relative_to(ROOT)
    if args.write:
        OUTPUT.write_text(text, encoding="utf-8")
        print(f"wrote {relative}")
    elif not OUTPUT.is_file() or OUTPUT.read_text(encoding="utf-8") != text:
        failed = True
        print(
            f"{relative} is out of date: run `uv run python scripts/check_licenses.py --write`",
            file=sys.stderr,
        )
    if not failed:
        print(f"{len(packages)} third-party packages, all licenses allowed by ADR-0001")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
