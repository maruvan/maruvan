"""yt-dlp (Unlicense) as a separate process (ADR-0009, ADR-0062).

Two kinds of runs, one address each:

- :meth:`YtDlp.look` asks for the document that ``-J`` prints: a video with its formats, or a
  list with its entries (``--flat-playlist``);
- :meth:`YtDlp.download` saves the files of a video from that document (``--load-info-json``),
  so the site is not asked for it again.

Everything that yt-dlp could do and an archive must not is off here, in the code (FR-AGT-07): the
settings and the plugins of the user, code from the network, a false ``X-Forwarded-For`` against
geographic restrictions, other JavaScript runtimes than Deno, which keeps the code of a site away
from files and the network. No option of a project becomes an argument as it is.

The document has signed addresses with the IP address of the user and, with a login, cookies. So
it stays in a private folder outside the capture, which goes away after the run (:class:`Private`);
what goes into the package is cleaned first (:mod:`.info`).

yt-dlp exits with 1 for every error, and the reason is a text after ``ERROR:``: :func:`reason_of`.
"""

from __future__ import annotations

import json
import re
import shutil
import tempfile
import urllib.request
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Self

from maruvan_core.context import JobContext
from maruvan_core.cookies import HEADER, StoredCookie
from maruvan_core.credentials import CookieLogin
from maruvan_core.tools import Tool, ToolMissing, ToolStatus, find_tool
from maruvan_core.warc import mask_urls_in_text

from ..external_tools import FFMPEG, YT_DLP
from .info import cut_short, is_list

DEFAULT_RPS = 2.0
PROGRESS_EVERY = 2
"""Seconds between two lines about a download."""
PROGRESS = "maruvan-progress "
SUBTITLE_FORMATS = "vtt/srt/best"
"""WebVTT first: browsers show it."""
NO_RUNTIME = re.compile(r"No supported JavaScript runtime", re.IGNORECASE)
CUT_LIST = re.compile(r"incomplete data|giving up|unable to download api page", re.IGNORECASE)
"""A warning after which a list may not be whole."""

REASONS: tuple[tuple[str, str], ...] = (
    ("disk_full", r"no space left on device|\[errno 28\]|not enough space on the disk"),
    ("drm", r"drm protected|drm-protected"),
    ("bot_check", r"not a bot|captcha"),
    ("rate_limited", r"http error 429|too many requests|rate-?limited"),
    (
        "geo_blocked",
        r"geo.?restrict|in your country|from your (?:location|country|region)|http error 451",
    ),
    ("upcoming", r"premieres in|premiere will begin|live event will begin|event has not started"),
    (
        "members_only",
        r"members.only|join this channel|available to .{0,40}members|subscribers? only"
        r"|only available (?:to|for) .{0,40}(?:members|subscribers|premium)|requires payment"
        r"|must be purchased|this video requires",
    ),
    ("private", r"private video|(?:video|playlist|channel|account) is private"),
    (
        "login",
        r"sign in|log ?in\b|logged.in|registered users|login required|authentication|--cookies",
    ),
    (
        "gone",
        r"video (?:is )?unavailable|(?:has|have|was|were) (?:been )?(?:removed|deleted|terminated)"
        r"|no longer (?:available|exists?)|(?:does not|doesn.t) exist|http error 4(?:04|10)"
        r"|(?:video|page|channel|playlist|user) not found",
    ),
    ("unsupported", r"unsupported url|is not a valid url"),
    ("no_format", r"requested format is not available|no video formats"),
    ("refused", r"http error 40[13]"),
    ("server_error", r"http error 5\d\d"),
    (
        "connection",
        r"timed out|connection (?:refused|reset|aborted|broken)|remote end closed|incompleteread"
        r"|name resolution|getaddrinfo|name or service not known|nodename nor servname"
        r"|network is unreachable|no route to host|failed to establish|unable to connect"
        r"|\bssl\b|certificate|failed to resolve",
    ),
    ("tool_outdated", r"please report this issue|unable to extract|unable to parse"),
)
"""Reasons by what yt-dlp says, the first that fits. A country comes before "unavailable",
because YouTube says both."""
_RULES = tuple((reason, re.compile(pattern, re.IGNORECASE)) for reason, pattern in REASONS)
PAGES = frozenset({"original_url", "webpage_url"})
ADVICE = re.compile(
    r"[;.]?\s*please report this issue on .*?yt-dlp -U|\s*Use --cookies.*"
    r"|\s*You might want to use a VPN.*",
    re.IGNORECASE | re.DOTALL,
)
"""What yt-dlp tells its own users to do. Here the options and the command are others."""
CAUSE = re.compile(r"\s*\(caused by .*\)$", re.DOTALL)
_CURLY = str.maketrans({"\u2019": "'", "\u2018": "'"})


def reason_of(message: str) -> str:
    """Why a video did not come, as a word for a program."""
    text = message.translate(_CURLY)
    return next((reason for reason, rule in _RULES if rule.search(text)), "failed")


@dataclass(frozen=True)
class Answer:
    """What came of one run."""

    info: dict[str, Any] | None = None
    """The document about the address, not cleaned."""
    error: str | None = None
    """The text of the last ``ERROR:``."""
    warnings: tuple[str, ...] = ()

    @property
    def reason(self) -> str:
        return reason_of(self.error or "")

    @property
    def said(self) -> str:
        """The error for a person. Its log has the whole text."""
        text = ADVICE.sub("", self.error or "yt-dlp gave no answer").strip()
        return mask_urls_in_text(CAUSE.sub("", text).rstrip(" .;"))

    @property
    def whole(self) -> bool:
        """Nothing says that a part of the list did not come."""
        if self.error is not None or cut_short(self.info or {}):
            return False
        return not any(CUT_LIST.search(text) for text in self.warnings)


@dataclass
class Listener:
    """The lines of one run."""

    ctx: JobContext
    about: str = ""
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    def __call__(self, stream: str, line: str) -> None:
        if line.startswith("ERROR:"):
            self.errors.append(line.removeprefix("ERROR:").strip())
        elif line.startswith("WARNING:"):
            self.warnings.append(line.removeprefix("WARNING:").strip())
        elif line.startswith(PROGRESS):
            numbers = [int(n) if n.isdigit() else None for n in line.split()[1:]]
            done, whole = (*numbers, None, None)[:2]
            self.ctx.events.progress(
                "video", done=done, total=whole, bytes_=done, current=self.about, message="bytes"
            )

    def answer(self, info: dict[str, Any] | None = None) -> Answer:
        return Answer(info, self.errors[-1] if self.errors else None, tuple(self.warnings))


class Private:
    """A folder that only the OS user can open, outside the capture: for the cookies of a login,
    for documents before they are cleaned and for the cache of yt-dlp."""

    def __init__(self, logins: Sequence[CookieLogin] = ()) -> None:
        self.folder = Path(tempfile.mkdtemp(prefix="maruvan-ytdlp-"))  # mode 0700
        self.cookies: Path | None = None
        self.secrets: tuple[str, ...] = ()
        lines = [line for login in logins for line in cookie_lines(login)]
        if lines:
            self.cookies = self.folder / "cookies.txt"  # yt-dlp writes there too
            self.cookies.write_text("\n".join([HEADER, *lines, ""]), encoding="utf-8")
            self.cookies.chmod(0o600)
            self.secrets = tuple(
                cookie.value for login in logins for cookie in login.cookies() if cookie.value
            )

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *exc: object) -> None:
        shutil.rmtree(self.folder, ignore_errors=True)


def cookie_lines(login: CookieLogin) -> list[str]:
    """The cookies of a login for its sites only (FR-AUTH-11): a cookie of ``.example.org`` for a
    login bound to ``video.example.org`` becomes one of that host and goes nowhere else."""
    lines = []
    for host in login.hosts:
        name = host.removeprefix("*.")
        for cookie in login.cookies():
            if cookie.expired() or not cookie.reaches(host):
                continue
            narrow = StoredCookie(
                domain=name,
                subdomains=host.startswith("*."),
                path=cookie.path,
                secure=cookie.secure,
                expires=cookie.expires,
                name=cookie.name,
                value=cookie.value,
                http_only=cookie.http_only,
            )
            lines.append(narrow.line())
    return lines


@dataclass(frozen=True)
class Choice:
    """Which formats of a video are saved."""

    quality: str
    joins: bool
    """ffmpeg is there and joins the picture and the sound that a site gives apart."""

    def args(self) -> list[str]:
        if self.quality == "audio":
            return ["--format", "ba/b"]
        args = ["--format", "bv*+ba/b" if self.joins else "b"]
        if self.quality != "best":
            args += ["--format-sort", f"res:{self.quality.removesuffix('p')}"]
        return args


@dataclass(frozen=True)
class YtDlp:
    tool: Tool
    ffmpeg: Tool | None = None

    @staticmethod
    def status() -> ToolStatus:
        return find_tool(YT_DLP)

    @classmethod
    def require(cls) -> YtDlp:
        """The usable tool, or :class:`ToolMissing` (exit code 4) saying how to install it."""
        status = cls.status()
        if not status.usable:
            raise ToolMissing(
                f"video.ytdlp needs yt-dlp: {status.message}; check with "
                "`maruvan tools status yt-dlp`",
                tool=YT_DLP.name,
            )
        ffmpeg = find_tool(FFMPEG)
        return cls(status.tool(), ffmpeg.tool() if ffmpeg.usable else None)

    @property
    def joins(self) -> bool:
        return self.ffmpeg is not None

    def _common(self, network: Mapping[str, Any], private: Private) -> list[str]:
        rps = network.get("per_host_rps") or DEFAULT_RPS
        args = [
            "--ignore-config",
            "--no-plugin-dirs",
            "--no-remote-components",
            "--no-update",
            *("--color", "never"),
            *("--xff", "never"),
            *("--sleep-requests", f"{1 / float(rps):g}"),
            *("--cache-dir", str(private.folder / "cache")),
        ]
        if network.get("tls_verify") is False:
            args.append("--no-check-certificates")
        if network.get("ca_bundle"):
            # SSL_CERT_FILE of the tool adapter names it, and certifi would be used in its place
            args += ["--compat-options", "no-certifi"]
        if private.cookies is not None:
            args += ["--cookies", str(private.cookies)]
        if self.ffmpeg is not None:
            args += ["--ffmpeg-location", self.ffmpeg.executable]
        return args

    async def look(
        self,
        ctx: JobContext,
        private: Private,
        url: str,
        choice: Choice,
        *,
        comments: int | None = 0,
        whole_list: bool = True,
        index: int | None = None,
    ) -> Answer:
        """The document about an address. ``comments``: how many to ask for, ``None`` for all.
        ``whole_list``: an address that names a video and a list is the list. ``index``: only
        this entry of the list, as a whole."""
        output = private.folder / "answer.json"
        args = [
            *self._common(ctx.network, private),
            "--dump-single-json",
            "--flat-playlist",
            "--yes-playlist" if whole_list else "--no-playlist",
            *choice.args(),
        ]
        if index is not None:
            args += ["--playlist-items", str(index)]
        if comments != 0:
            args.append("--write-comments")
            if comments is not None:
                args += ["--extractor-args", f"youtube:max_comments={comments}"]
        listener = Listener(ctx)
        try:
            await self.tool.run(
                [*args, "--", url],
                ctx,
                cwd=private.folder,
                env=environment(ctx.network),
                secrets=private.secrets,
                on_line=listener,
                output=output,
            )
            info = _document(output)
            if listener.errors and info and is_list(info) and not any(info.get("entries") or ()):
                info = None  # the list broke off before its first entry: nothing is known of it
            return listener.answer(info)
        finally:
            output.unlink(missing_ok=True)

    async def download(
        self,
        ctx: JobContext,
        private: Private,
        info: Mapping[str, Any],
        folder: Path,
        choice: Choice,
        about: str,
        *,
        picture: bool = True,
    ) -> Answer:
        """The files of a video in ``folder``: ``media.*``, unless the ``picture`` is known,
        ``thumb.*`` and ``sub.LANG.*``. What an earlier run left there is not downloaded again."""
        document = private.folder / "video.info.json"
        # without its page: yt-dlp would begin again there when something does not come
        alone = {name: value for name, value in info.items() if name not in PAGES}
        document.write_text(json.dumps(alone), encoding="utf-8")
        folder.mkdir(parents=True, exist_ok=True)
        # the formats whose size was looked at
        chosen = info.get("format_id")
        formats = ["--format", str(chosen)] if chosen else choice.args()
        args = [
            *self._common(ctx.network, private),
            *formats,
            "--continue",
            # else a subtitle that is not there ends the whole video; the errors of the video
            # itself are told all the same
            "--ignore-errors",
            "--abort-on-unavailable-fragments",
            "--write-thumbnail",
            # in the working folder: a path may have signs of a template
            *("--output", "media.%(ext)s"),
            *("--output", "thumbnail:thumb.%(ext)s"),
            *("--output", "subtitle:sub.%(ext)s"),
            "--newline",
            *("--progress-delta", str(PROGRESS_EVERY)),
            *(
                "--progress-template",
                f"download:{PROGRESS}%(progress.downloaded_bytes)d %(progress.total_bytes)d",
            ),
        ]
        if info.get("subtitles") or info.get("automatic_captions"):
            args += ["--write-subs", "--write-auto-subs", "--sub-langs", "all"]
            args += ["--sub-format", SUBTITLE_FORMATS]
        if not picture:
            args.append("--skip-download")
        elif self.ffmpeg is not None and self.ffmpeg.software() not in ctx.software:
            ctx.software.append(self.ffmpeg.software())  # yt-dlp runs it (FR-TOOL-05)
        listener = Listener(ctx, about)
        try:
            result = await self.tool.run(
                [*args, "--load-info-json", document],
                ctx,
                cwd=folder,
                env=environment(ctx.network),
                secrets=private.secrets,
                on_line=listener,
            )
            if result.returncode and not listener.errors:
                listener.errors.append(next(iter(reversed(result.tail)), "no message"))
            return listener.answer()
        finally:
            document.unlink(missing_ok=True)


def environment(network: Mapping[str, Any]) -> dict[str, str]:
    """What yt-dlp gets besides the variables of every tool.

    With ``HTTP_PROXY`` alone it sends https there too. The requests of Maruvan do not, and both
    have to take the same way."""
    env = {"YTDLP_NO_PLUGINS": "1"}
    proxies = urllib.request.getproxies()
    if not network.get("proxy") and proxies.get("http") and not proxies.get("https"):
        # the first may come from the settings of the system, which are not read any more
        env["HTTP_PROXY"] = proxies["http"]
        env["HTTPS_PROXY"] = proxies.get("all") or "__noproxy__"  # a word of yt-dlp
    return env


def _document(path: Path) -> dict[str, Any] | None:
    """The document that yt-dlp printed; after an error there is none, or ``null``."""
    try:
        document = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return document if isinstance(document, dict) else None


def warnings_about(warnings: Iterable[str]) -> list[str]:
    """What the user has to do after the warnings of yt-dlp; the rest is in its log."""
    if any(NO_RUNTIME.search(text) for text in warnings):
        return [
            "yt-dlp has no JavaScript runtime: YouTube gives it only some of the formats. "
            "`maruvan tools install yt-dlp` installs it with Deno"
        ]
    return []


__all__ = [
    "Answer",
    "Choice",
    "Listener",
    "Private",
    "YtDlp",
    "cookie_lines",
    "reason_of",
    "warnings_about",
]
