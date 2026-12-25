"""External tools of the built-in strategies (FR-TOOL-01, ADR-0009).

Registered in the ``maruvan.tools`` entry point group. Strategies refer to them as
``tool:<name>``; ``maruvan tools status`` shows whether they are installed. Maruvan never
installs them by itself (FR-TOOL-03): the install hint tells a person how, and
``maruvan tools install`` puts the Python ones, after the user's yes, into the managed folder.
"""

from __future__ import annotations

from maruvan_core.exitcodes import ExitCode
from maruvan_core.tools import ToolSpec

READPST = ToolSpec(
    name="readpst",
    title="libpst: PST and OST mailboxes to EML",
    version_args=("-V",),
    license="GPL-2.0-or-later",
    copyleft=True,
    homepage="https://www.five-ten-sg.com/libpst/",
    install_hint="brew install libpst, apt install pst-utils or dnf install libpst",
    # readpst has no exit code contract: any non-zero code is an error
    exit_codes={0: ExitCode.OK},
)

WPARC = ToolSpec(
    name="wparc",
    title="Ruarxive wparc: WordPress REST API archiver",
    # 1.0.9 sends the login None:None and ignores the netrc file with the login of the user
    versions=">=1.0.8,!=1.0.9,<2",
    pinned="1.0.10",
    # wparc has no version command: the version comes from its package metadata
    version_args=(),
    distribution="wparc",
    license="MIT",
    homepage="https://github.com/ruarxive/wparc",
    install_hint=(
        "maruvan tools install wparc, or uv tool install wparc==1.0.10 "
        "(or pipx install wparc==1.0.10)"
    ),
    install_size="~20 MB",
)

YDISKARC = ToolSpec(
    name="ydiskarc",
    title="Ruarxive ydiskarc: Yandex Disk public resources archiver",
    versions=">=1.1,<2",
    pinned="1.1.0",
    version_args=("version",),
    distribution="ydiskarc",
    license="MIT",
    homepage="https://github.com/ruarxive/ydiskarc",
    install_hint=(
        "maruvan tools install ydiskarc, or uv tool install ydiskarc==1.1.0 --with tqdm "
        "(or pipx install ydiskarc==1.1.0 and pipx inject ydiskarc tqdm)"
    ),
    install_size="~20 MB",
    # ydiskarc 1.1.0 imports tqdm in every command that downloads and does not declare it
    also_install=("tqdm",),
)

__all__ = ["READPST", "WPARC", "YDISKARC"]
