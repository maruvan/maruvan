"""External tools of the built-in strategies (FR-TOOL-01, ADR-0009).

Registered in the ``maruvan.tools`` entry point group. Strategies refer to them as
``tool:<name>``; ``maruvan tools status`` shows whether they are installed. Maruvan never
installs them by itself (FR-TOOL-03): the install hint tells a person how, and
``maruvan tools install`` puts the Python ones, after the user's yes, into the managed folder.
"""

from __future__ import annotations

from maruvan_core.containers import ContainerImage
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

YT_DLP = ToolSpec(
    name="yt-dlp",
    title="yt-dlp: videos of YouTube, VK Video, RuTube and many other sites",
    # --js-runtimes and --no-remote-components came with this version
    versions=">=2025.11.12",
    pinned="2026.12.12",
    distribution="yt-dlp",
    # YouTube needs yt-dlp-ejs, which is in "default", and a JavaScript runtime
    extras=("default", "deno"),
    rolling=True,
    license="Unlicense",
    homepage="https://github.com/yt-dlp/yt-dlp",
    install_hint=(
        'maruvan tools install yt-dlp, or uv tool install "yt-dlp[default,deno]" '
        '(or pipx install "yt-dlp[default,deno]")'
    ),
    install_size="~150 MB, most of it the JavaScript runtime Deno",
    # 1: an error, 2: wrong arguments; 100 and 101 come only with options Maruvan does not use
    exit_codes={0: ExitCode.OK, 1: ExitCode.ERROR, 2: ExitCode.USAGE},
)

FFMPEG = ToolSpec(
    name="ffmpeg",
    title="FFmpeg: joins the picture and the sound that video sites give apart",
    version_args=("-version",),
    version_pattern=r"ffmpeg version n?(\d+(?:\.\d+)+)",
    license="LGPL-2.1-or-later or GPL-2.0-or-later, as it was built",
    copyleft=True,
    homepage="https://ffmpeg.org/",
    install_hint="brew install ffmpeg, apt install ffmpeg or winget install ffmpeg",
    exit_codes={0: ExitCode.OK},
)

BROWSERTRIX = ToolSpec(
    name="browsertrix-crawler",
    title="Browsertrix Crawler: large and difficult sites in a browser, in a container",
    pinned="1.15.6",
    # the index of the tag 1.15.6, for amd64 and arm64: a new version is a change of both
    image=ContainerImage(
        "docker.io/webrecorder/browsertrix-crawler",
        "sha256:6e6e84ce2936624ed826194b41e7f9c09d29331eb41dd51f98ca6c0f6ca6e65d",
    ),
    license="AGPL-3.0-or-later",
    copyleft=True,
    homepage="https://github.com/webrecorder/browsertrix-crawler",
    install_hint=("install Docker or Podman, then maruvan tools install browsertrix-crawler"),
    install_size="~1 GB to download, ~3 GB on the disk",
    exit_codes={0: ExitCode.OK},
)

__all__ = ["BROWSERTRIX", "FFMPEG", "READPST", "WPARC", "YDISKARC", "YT_DLP"]
