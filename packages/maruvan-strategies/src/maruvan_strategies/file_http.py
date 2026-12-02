"""Strategy ``file.http``: a file by direct URL (strategy catalog, section 1.9)."""

from __future__ import annotations

import datetime as dt
import email.message
import email.utils
import gzip
import re
import shutil
import zlib
from pathlib import Path, PurePosixPath
from typing import Any, ClassVar, Literal
from urllib.parse import unquote, urlsplit

from pydantic import BaseModel, ByteSize, ConfigDict, Field

from maruvan_core import ftp
from maruvan_core.context import JobContext
from maruvan_core.errors import UsageError
from maruvan_core.exitcodes import ExitCode
from maruvan_core.http import Exchange
from maruvan_core.ids import new_id
from maruvan_core.package import sha256_file
from maruvan_core.plugin_api import Assessment, Capability, ResourceCandidate, RunOutput
from maruvan_core.warc import mask_headers, mask_url

_WINDOWS_RESERVED = re.compile(r"^(con|prn|aux|nul|com[1-9]|lpt[1-9])(\..*)?$", re.IGNORECASE)
_UNSAFE_CHARS = re.compile(r'[\x00-\x1f\x7f<>:"/\\|?*]')
MAX_NAME_BYTES = 200


class FileHttpOptions(BaseModel):
    model_config = ConfigDict(extra="forbid")

    max_bytes: ByteSize | None = Field(default=None, description="Refuse files larger than this.")
    payload_policy: Literal["auto", "files-only", "warc-only", "both"] = Field(
        default="auto",
        description=(
            "Where the file body goes: files/ and WARC (both), only one of them, or auto: "
            "both up to payload_threshold, files-only above it (FR-REC-04)."
        ),
    )
    payload_threshold: ByteSize = Field(default=ByteSize(100_000_000))
    expected_sha256: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")


class FileHttp:
    id: ClassVar[str] = "file.http"
    version: ClassVar[str] = "0.1.0"
    title: ClassVar[dict[str, str]] = {"ru": "Файл по ссылке", "en": "File by URL"}
    description: ClassVar[dict[str, str]] = {
        "ru": "Загрузка файла по прямой ссылке с записью обмена в WARC и проверкой sha256",
        "en": "Download a file by direct URL, record the exchange in WARC and check sha256",
    }
    resource_types: ClassVar[frozenset[str]] = frozenset({"file"})
    capabilities: ClassVar[frozenset[Capability]] = frozenset({"warc_output"})
    experimental: ClassVar[bool] = False
    requires: ClassVar[tuple[str, ...]] = ()
    Options: ClassVar[type[BaseModel]] = FileHttpOptions

    def assess(self, candidate: ResourceCandidate) -> Assessment:
        applicable = candidate.resource_type == "file" or candidate.scope == "file"
        return Assessment(applicable=applicable, score=0.9 if applicable else 0.0)

    async def estimate(
        self, ctx: JobContext, candidate: ResourceCandidate, options: BaseModel
    ) -> dict[str, Any]:
        opts = FileHttpOptions.model_validate(options.model_dump())
        if candidate.canonical_url.startswith("ftp://"):
            return {
                "url": candidate.canonical_url,
                "filename": _filename(candidate.canonical_url, None),
                "estimate": {"requests": 1, "bytes": None},
                "warnings": ["FTP: the size is known only after the download"],
            }
        head = await ctx.http.head(candidate.canonical_url)
        length = head.headers.get("content-length")
        size = int(length) if length and length.isdigit() else None
        warnings = []
        if head.status >= 400:
            warnings.append(f"HEAD returned HTTP {head.status}; GET may still work")
        if size is None:
            warnings.append("size is unknown: the server did not send Content-Length")
        elif opts.max_bytes is not None and size > opts.max_bytes:
            warnings.append(f"file is larger than max_bytes ({size} > {int(opts.max_bytes)})")
        return {
            "url": head.url,
            "redirects": head.redirects,
            "content_type": head.headers.get("content-type"),
            "filename": _filename(head.url, head.headers.get("content-disposition")),
            "estimate": {"requests": 2 + len(head.redirects), "bytes": size},
            "warnings": warnings,
        }

    async def run(
        self, ctx: JobContext, candidate: ResourceCandidate, options: BaseModel
    ) -> RunOutput:
        opts = FileHttpOptions.model_validate(options.model_dump())
        package = ctx.require_package()
        recorder = ctx.start_warc("api", prefix="file")
        max_bytes = int(opts.max_bytes) if opts.max_bytes else None
        fetched: ftp.FtpResult | None = None
        if candidate.canonical_url.startswith("ftp://"):  # FR-NET-15
            fetched = await ftp.ftp_get(
                candidate.canonical_url,
                max_bytes=max_bytes,
                timeout=ctx.http.read_timeout,
                temp_dir=package.tmp,
                local_address=ctx.http.local_address,
            )
            exchange = _ftp_exchange(fetched)
            if fetched.is_directory or fetched.truncated:
                exchange.body_path.unlink(missing_ok=True)
                raise UsageError(
                    f"{candidate.canonical_url} is an FTP directory: save it with web.site.http"
                    if fetched.is_directory
                    else f"{candidate.canonical_url} exceeds max_bytes={max_bytes}; "
                    "raise the limit in the project options"
                )
        else:
            exchange = await ctx.http.download(candidate.canonical_url, max_bytes=max_bytes)
        try:
            policy = opts.payload_policy
            if policy == "auto":
                policy = "both" if exchange.size <= opts.payload_threshold else "files-only"

            name = _unique_name(
                package.path("files"),
                _filename(exchange.url, exchange.header("content-disposition")),
            )
            relpath = f"files/{name}"
            file_sha256 = exchange.sha256
            file_size = exchange.size
            if policy in ("both", "files-only"):
                file_sha256, file_size = store_body(exchange, package.path(relpath))
                package.register(relpath, "file", _mime(exchange))

            if fetched is not None and policy in ("both", "warc-only"):
                ids = ftp.record(recorder, fetched)
                record_id = ids["resource"]
            elif fetched is not None:
                record_id = recorder.write_metadata(
                    exchange.url,
                    {
                        "ftp-reply": fetched.reply,
                        "ftp-control": " | ".join(fetched.control),
                        "payload-sha256": exchange.sha256,
                        "payload-length": exchange.size,
                        "payload-stored-at": f"data/{relpath}",
                    },
                )
                ids = {"file": recorder.files[-1].name}
            elif policy in ("both", "warc-only"):
                with exchange.body_path.open("rb") as payload:
                    ids = recorder.write_exchange(
                        method="GET",
                        url=exchange.url,
                        request_headers=exchange.request_headers,
                        status=exchange.status,
                        reason=exchange.reason,
                        http_version=exchange.http_version,
                        response_headers=exchange.response_headers,
                        payload=payload,
                        payload_length=exchange.size,
                        ip_address=exchange.ip,
                    )
                record_id = ids["response"]
            else:
                ids = recorder.write_request_and_metadata(
                    method="GET",
                    url=exchange.url,
                    request_headers=exchange.request_headers,
                    fields={
                        "response-status": f"{exchange.status} {exchange.reason}",
                        **{
                            f"response-header-{k.lower()}": v
                            for k, v in mask_headers(
                                exchange.response_headers, recorder.masked_headers
                            )
                        },
                        "payload-sha256": exchange.sha256,
                        **({"server-ip-address": exchange.ip} if exchange.ip else {}),
                        "payload-length": exchange.size,
                        "payload-stored-at": f"data/{relpath}",
                    },
                )
                record_id = ids["metadata"]
        finally:
            exchange.body_path.unlink(missing_ok=True)

        warc_relpath = f"data/api/{ids['file']}"
        checksum_match = (
            None if opts.expected_sha256 is None else opts.expected_sha256 == file_sha256
        )
        entity = _entity(
            ctx,
            exchange,
            name,
            relpath if policy != "warc-only" else None,
            file_sha256,
            file_size,
            checksum_match,
            warc_relpath,
            record_id,
        )
        output = RunOutput(
            entities=[entity],
            stats={"entities": {"file": 1}, "bytes": exchange.size, "errors": 0},
            coverage={"complete": True, "payload_policy": policy, "redirects": exchange.redirects},
        )
        if checksum_match is False:
            output.exit_code = int(ExitCode.INVALID)
            output.message = (
                f"sha256 mismatch: expected {opts.expected_sha256}, got {file_sha256}; "
                "the file is saved, check the source"
            )
            ctx.events.warning(output.message)
        return output


def _ftp_exchange(result: ftp.FtpResult) -> Exchange:
    """An FTP file in the shape of an HTTP exchange, for naming and storing."""
    return Exchange(
        url=result.url,
        status=result.reply,
        reason="",
        http_version="FTP",
        request_headers=[],
        response_headers=[("Content-Type", result.mime)],
        body_path=result.body_path,
        size=result.size,
        sha256=result.sha256,
        sha1=result.sha1,
        ip=result.ip,
    )


def store_body(exchange: Exchange, target: Path) -> tuple[str, int]:
    """Copy the body into files/, decoding gzip or deflate transfer coding of the content."""
    encoding = (exchange.header("content-encoding") or "identity").lower()
    if encoding in ("gzip", "x-gzip"):
        with gzip.open(exchange.body_path, "rb") as src, target.open("wb") as dst:
            shutil.copyfileobj(src, dst)
    elif encoding == "deflate":
        target.write_bytes(zlib.decompress(exchange.body_path.read_bytes()))
    else:
        shutil.copyfile(exchange.body_path, target)
    if encoding in ("identity", ""):
        return exchange.sha256, exchange.size
    return sha256_file(target), target.stat().st_size


def _entity(
    ctx: JobContext,
    exchange: Exchange,
    name: str,
    relpath: str | None,
    sha256: str,
    size: int,
    checksum_match: bool | None,
    warc_relpath: str,
    record_id: str,
) -> dict[str, Any]:
    file_info: dict[str, Any] | None = None
    if relpath is not None:
        file_info = {
            "path": f"data/{relpath}",
            "size": size,
            "mime": _mime(exchange),
            "sha256": sha256,
            "source_checksums": {},
            "checksum_match": checksum_match,
        }
    url = mask_url(exchange.url)  # as in WARC-Target-URI (FR-REC-02)
    return {
        "id": new_id("ent"),
        "project_id": ctx.project_id,
        "kind": "file",
        "platform": None,
        "native_id": url,
        "url": url,
        "parent_id": None,
        "author": None,
        "created_at": _last_modified(exchange.header("last-modified")),
        "title": name,
        "file": file_info,
        "extra": {
            "http_status": exchange.status,
            "redirects": list(map(mask_url, exchange.redirects)),
        },
        "raw_ref": {"capture_id": ctx.capture_id, "artifact": warc_relpath, "locator": record_id},
        "first_seen_capture_id": ctx.capture_id,
        "last_seen_capture_id": ctx.capture_id,
        "deleted_detected_at": None,
        "content_hash": f"sha256:{sha256}",
    }


def _filename(url: str, content_disposition: str | None) -> str:
    """File name from Content-Disposition (RFC 6266, including filename*) or from the URL."""
    name = None
    if content_disposition:
        message = email.message.Message()
        message["content-disposition"] = content_disposition
        name = message.get_filename()
    if not name:
        name = unquote(PurePosixPath(urlsplit(url).path).name)
    return safe_filename(name or "download")


def safe_filename(name: str) -> str:
    """Make a name safe on all platforms (FR-STO-12)."""
    name = name.replace("\\", "/").rsplit("/", 1)[-1]
    name = _UNSAFE_CHARS.sub("_", name).strip(" .")
    if not name or name in (".", ".."):
        name = "download"
    if _WINDOWS_RESERVED.match(name):
        name = f"_{name}"
    encoded = name.encode("utf-8")
    if len(encoded) > MAX_NAME_BYTES:
        stem, dot, ext = name.rpartition(".")
        if not dot or len(ext.encode("utf-8")) > 20:
            stem, ext = name, ""
        budget = MAX_NAME_BYTES - len(ext.encode("utf-8")) - (1 if ext else 0)
        stem = stem.encode("utf-8")[:budget].decode("utf-8", "ignore")
        name = f"{stem}.{ext}" if ext else stem
    return name


def _unique_name(directory: Path, name: str) -> str:
    candidate, counter = name, 1
    stem, dot, ext = name.rpartition(".")
    if not dot:
        stem, ext = name, ""
    while (directory / candidate).exists():
        candidate = f"{stem}-{counter}.{ext}" if ext else f"{stem}-{counter}"
        counter += 1
    return candidate


def _mime(exchange: Exchange) -> str | None:
    value = exchange.header("content-type")
    return value.split(";", 1)[0].strip() if value else None


def _last_modified(value: str | None) -> str | None:
    if not value:
        return None
    try:
        parsed = email.utils.parsedate_to_datetime(value)
    except (TypeError, ValueError):
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=dt.UTC)
    return parsed.astimezone(dt.UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


__all__ = ["FileHttp", "FileHttpOptions", "safe_filename", "store_body"]
