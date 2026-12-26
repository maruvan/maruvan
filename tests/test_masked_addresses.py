"""Addresses that end with a masked secret, read back from the headers of WARC records
(FR-REC-02). ``?token=<masked>`` ends with a bracket that is a part of the address."""

from __future__ import annotations

import io
from pathlib import Path

import pytest
from warcio.warcwriter import WARCWriter

from capture_contract import check_capture
from channel_fixture import png
from documents_fixture import MIMES, pdf
from maruvan_core.export import iter_entities
from maruvan_core.recorded import Contents, place_of
from maruvan_core.records import Records
from maruvan_core.wacz import original_of, saved_image
from maruvan_core.warc import header_address
from maruvan_core.warcread import Saved, saved_responses
from papers_site import Answer, crawl, serve_papers

PICTURE = png(24, 16, (200, 120, 20))
PAPER = pdf("The oath of a keeper")
SITE = {
    "/lamp.png?token=x": Answer(PICTURE, "image/png"),
    "/lamp-again.png": Answer(PICTURE, "image/png"),
    "/oath.pdf?token=x": Answer(PAPER, MIMES["pdf"]),
    "/oath-again.pdf": Answer(PAPER, MIMES["pdf"]),
}
"""A picture and a document at two addresses each: the second record of each is a revisit that
names the first address."""


@pytest.fixture(scope="module")
def saved(tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, str]:
    """A capture of the site and the address of the site."""
    with serve_papers(SITE) as url:
        result = crawl(tmp_path_factory.mktemp("masked"), url)
    assert result.exit_code == 0 and result.capture_dir, result.message
    return result.capture_dir, url


def records(capture: Path, tmp: Path) -> dict[str, Saved]:
    [warc] = (capture / "data/web/archive").glob("*.warc.gz")
    return {one.captured.url: one for one in saved_responses(warc, tmp)}


@pytest.mark.parametrize(
    ("header", "address"),
    [
        ("https://a.org/f?token=<masked>", "https://a.org/f?token=<masked>"),
        ("https://a.org/f?token=<masked>&page=2", "https://a.org/f?token=<masked>&page=2"),
        ("https://t.me/+<masked>", "https://t.me/+<masked>"),
        ("https://a.org/f", "https://a.org/f"),
        # some programs put an address into brackets
        ("<https://a.org/f>", "https://a.org/f"),
        (" <https://a.org/f?token=<masked>> ", "https://a.org/f?token=<masked>"),
        ("", ""),
        (None, ""),
    ],
)
def test_only_brackets_around_an_address_are_taken_away(header: str | None, address: str) -> None:
    assert header_address(header) == address


def test_fr_rec_02_records_have_their_whole_addresses(
    saved: tuple[Path, str], tmp_path: Path
) -> None:
    capture, url = saved
    found = records(capture, tmp_path)
    for first, again in (("/lamp.png", "/lamp-again.png"), ("/oath.pdf", "/oath-again.pdf")):
        assert found[f"{url}{first}?token=<masked>"].record_type == "response"
        repeated = found[f"{url}{again}"]
        assert repeated.record_type == "revisit"
        assert repeated.refers_to == f"{url}{first}?token=<masked>"


def test_a_repeated_picture_is_found(saved: tuple[Path, str], tmp_path: Path) -> None:
    capture, url = saved
    for address in ("/lamp.png?token=<masked>", "/lamp-again.png"):
        found = saved_image(capture / "data/web", url + address, tmp_path)
        assert found is not None, address
        assert (found[0].read_bytes(), found[1]) == (PICTURE, "image/png")


def test_a_repeated_document_is_read(saved: tuple[Path, str], tmp_path: Path) -> None:
    capture, url = saved
    papers = {one["url"]: one for one in iter_entities(capture) if one["kind"] == "file"}
    assert set(papers) == {f"{url}/oath.pdf?token=<masked>", f"{url}/oath-again.pdf"}
    with Contents() as contents:
        for address, entity in papers.items():
            place = place_of(entity)
            assert place is not None, address
            assert contents.file(capture.resolve(), place).read_bytes() == PAPER
    repeated = records(capture, tmp_path)[f"{url}/oath-again.pdf"]
    original = original_of(capture / "data/web", repeated.refers_to, repeated.digest)
    assert original is not None
    check_capture(capture)  # the normalizer makes the same entities from the records


def test_fr_view_61_the_list_of_records_shows_the_whole_address(
    saved: tuple[Path, str], tmp_path: Path
) -> None:
    capture, url = saved
    [warc] = (capture / "data/web/archive").glob("*.warc.gz")
    shown = Records(warc, tmp_path / "records", lambda: False)
    try:
        address = f"{url}/lamp.png?token=<masked>"
        [first] = shown.page(query="lamp.png <masked>", kind="response")["records"]
        assert (first["url"], first["address"]) == (address, address)
        [again] = shown.page(kind="revisit", query="lamp")["records"]
        item = shown.item(again["record"])
        assert item is not None
        assert item["same_as"]["url"] == address
        assert item["same_as"]["record"]["record"] == first["record"]
    finally:
        shown.close()


def test_a_revisit_of_another_program_has_brackets(tmp_path: Path) -> None:
    """warcio takes them away from WARC-Target-URI only."""
    path = tmp_path / "other.warc.gz"
    with path.open("wb") as stream:
        writer = WARCWriter(stream, gzip=True)
        headers = {"WARC-Refers-To-Target-URI": "<https://a.org/f?token=<masked>>"}
        writer.write_record(
            writer.create_warc_record(
                "<https://a.org/again?token=<masked>>",
                "response",
                payload=io.BytesIO(b"HTTP/1.1 200 OK\r\nContent-Type: text/plain\r\n\r\nwords"),
                warc_headers_dict=headers,
            )
        )
    [one] = saved_responses(path, tmp_path)
    assert one.captured.url == "https://a.org/again?token=<masked>"
    assert one.refers_to == "https://a.org/f?token=<masked>"
