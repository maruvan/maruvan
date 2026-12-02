"""CDXJ keys of the WACZ layout and masking of URL headers (FR-VIEW-11, FR-REC-02)."""

from __future__ import annotations

import io
import json
from pathlib import Path

import pytest
from warcio.archiveiterator import ArchiveIterator

from maruvan_core.warc import WarcRecorder, mask_headers
from maruvan_core.web import index_entry, request_query, surt


@pytest.mark.parametrize(
    ("url", "key"),
    [
        ("https://www.Example.org/A?B=1", "org,example)/a?b=1"),
        ("http://x.org/p?z=1&a=2&a=1&b", "org,x)/p?a=1&a=2&b&z=1"),
        ("http://127.0.0.1:8080/js/", "1,0,0,127:8080)/js/"),
        ("http://x.org", "org,x)/"),
        ("urn:maruvan:screenshot:http://x.org/a/", "urn:maruvan:screenshot:http://x.org/a/"),
    ],
)
def test_surt_sorts_query_and_keeps_other_schemes(url: str, key: str) -> None:
    assert surt(url) == key


@pytest.mark.parametrize(
    ("mime", "body", "query"),
    [
        ("application/json", b'{"a": 1, "b": [2, 3], "c": {"a": 0}}', "a=1&b=2&b.2_=3&a.2_=0"),
        ("application/x-www-form-urlencoded", b"q=a+b&x=%20y", "q=a b&x= y"),
        ("text/plain", b"not json", "__wb_post_data=bm90IGpzb24="),
        (None, b"\x00\x01", "__wb_post_data=AAE="),
        ("application/json", b"{broken", ""),
    ],
)
def test_request_query_as_cdxj_indexer(mime: str | None, body: bytes, query: str) -> None:
    assert request_query("POST", mime, body) == query
    assert request_query("GET", mime, body) == ""


def test_post_entry_has_method_and_body_in_the_key() -> None:
    key, _, data = index_entry(
        url="http://x.org/api?v=1",
        warc_date="2026-12-02T10:00:00Z",
        mime="application/json",
        status=200,
        digest="sha1:X",
        length="10",
        offset="0",
        filename="a.warc.gz",
        method="POST",
        request_type="application/json",
        request_body=b'{"q": "z"}',
    )
    assert key == "org,x)/api?__wb_method=post&q=z&v=1"
    assert data["method"] == "POST" and data["requestBody"] == "q=z"


def test_resource_entry_has_no_status() -> None:
    _, _, data = index_entry(
        url="urn:maruvan:screenshot:http://x.org/",
        warc_date="2026-12-02T10:00:00Z",
        mime="image/png",
        status=0,
        digest="sha1:X",
        length="10",
        offset="0",
        filename="a.warc.gz",
        record_type="resource",
    )
    assert "status" not in data and data["mime"] == "image/png"


def test_url_headers_lose_secret_parameters() -> None:
    headers = mask_headers(
        [
            ("Referer", "http://x.org/page?token=abc&page=2"),
            ("Location", "/next?api_key=abc"),
            ("Authorization", "Bearer abc"),
            ("Accept", "*/*"),
        ]
    )
    assert "abc" not in json.dumps(headers)
    assert headers[0] == ("Referer", "http://x.org/page?token=<masked>&page=2")
    assert headers[3] == ("Accept", "*/*")


def test_request_body_and_resource_records(tmp_path: Path) -> None:
    recorder = WarcRecorder(tmp_path, "t", {})
    recorder.write_exchange(
        method="POST",
        url="http://x.org/api",
        request_headers=[("Host", "x.org"), ("Content-Type", "application/json")],
        status=200,
        reason="OK",
        http_version="HTTP/1.1",
        response_headers=[("Content-Type", "application/json")],
        payload=io.BytesIO(b"{}"),
        payload_length=2,
        request_body=b'{"q": 1}',
    )
    ids = recorder.write_resource("urn:maruvan:dom:http://x.org/", "text/html", b"<html>")
    recorder.close()
    assert ids["resource"] and ids["payload_digest"].startswith("sha1:")
    with recorder.files[0].open("rb") as fh:
        found = {r.rec_type: r.content_stream().read() for r in ArchiveIterator(fh)}
    assert found["request"] == b'{"q": 1}'
    assert found["resource"] == b"<html>"
