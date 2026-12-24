"""Documents made without the programs that people make them with, for the text of documents in
the search (FR-SRCH-02): PDF, DOCX and ODT."""

from __future__ import annotations

import hashlib
import io
import zipfile
from pathlib import Path
from typing import Any
from xml.sax.saxutils import escape

from search_fixture import capture, entity

WORD = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
MIMES = {
    "pdf": "application/pdf",
    "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "odt": "application/vnd.oasis.opendocument.text",
    "txt": "text/plain",
    "md": "text/markdown",
}


def pdf(*pages: str, content: list[bytes] | None = None) -> bytes:
    """A PDF with a text on each page, in any letters: the glyphs have the numbers of the
    letters. ``content`` takes the place of what the pages have, for damaged ones."""
    bodies = content or [_page(text) for text in pages]
    first = 6
    kids = " ".join(f"{first + 2 * n} 0 R" for n in range(len(bodies)))
    cmap = (
        b"/CIDInit /ProcSet findresource begin 12 dict begin begincmap /CMapName /A def "
        b"/CMapType 2 def 1 begincodespacerange <0000> <FFFF> endcodespacerange "
        b"1 beginbfrange <0000> <FFFF> <0000> endbfrange endcmap end end"
    )
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        f"<< /Type /Pages /Kids [{kids}] /Count {len(bodies)} >>".encode(),
        b"<< /Type /Font /Subtype /Type0 /BaseFont /Any /Encoding /Identity-H "
        b"/DescendantFonts [4 0 R] /ToUnicode 5 0 R >>",
        b"<< /Type /Font /Subtype /CIDFontType2 /BaseFont /Any /DW 600 "
        b"/CIDSystemInfo << /Registry (Adobe) /Ordering (Identity) /Supplement 0 >> >>",
        b"<< /Length %d >>\nstream\n%s\nendstream" % (len(cmap), cmap),
    ]
    for number, body in enumerate(bodies):
        objects += [
            b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 600 800] /Contents %d 0 R "
            b"/Resources << /Font << /F1 3 0 R >> >> >>" % (first + 2 * number + 1),
            b"<< /Length %d >>\nstream\n%s\nendstream" % (len(body), body),
        ]
    out, places = b"%PDF-1.7\n", []
    for number, one in enumerate(objects, 1):
        places.append(len(out))
        out += b"%d 0 obj\n%s\nendobj\n" % (number, one)
    table = b"".join(b"%010d 00000 n \n" % place for place in places)
    size = len(objects) + 1
    return (
        out + b"xref\n0 %d\n0000000000 65535 f \n%s" % (size, table) + b"trailer << /Size %d "
        b"/Root 1 0 R >>\nstartxref\n%d\n%%%%EOF" % (size, len(out))
    )


def _page(text: str) -> bytes:
    lines = [f"<{line.encode('utf-16-be').hex()}> Tj 0 -20 Td" for line in text.split("\n")]
    return f"BT /F1 12 Tf 40 700 Td {' '.join(lines)} ET".encode()


def locked(data: bytes, password: str = "", owner: str = "owner") -> bytes:
    """The PDF encrypted with AES: without a ``password`` it only may not be changed."""
    from pypdf import PdfReader, PdfWriter

    writer = PdfWriter(clone_from=PdfReader(io.BytesIO(data)))
    writer.encrypt(password, owner, algorithm="AES-256")
    out = io.BytesIO()
    writer.write(out)
    return out.getvalue()


def docx(*paragraphs: str, body: str = "", notes: str = "") -> bytes:
    """A Word document; ``body`` is more of its XML."""
    text = "".join(f"<w:p><w:r><w:t>{escape(one)}</w:t></w:r></w:p>" for one in paragraphs)
    parts = {"word/document.xml": f"<w:document {{ns}}><w:body>{text}{body}</w:body></w:document>"}
    if notes:
        note = f"<w:footnote><w:p><w:r><w:t>{notes}</w:t></w:r></w:p></w:footnote>"
        parts["word/footnotes.xml"] = f"<w:footnotes {{ns}}>{note}</w:footnotes>"
    ns = f'xmlns:w="{WORD}" xmlns:mc="http://schemas.openxmlformats.org/markup-compatibility/2006"'
    return zipped({name: xml.replace("{ns}", ns) for name, xml in parts.items()})


def odt(*paragraphs: str, body: str = "", manifest: str = "") -> bytes:
    """An OpenDocument text; ``body`` is more of its XML."""
    text = "".join(f"<text:p>{escape(one)}</text:p>" for one in paragraphs)
    names = "".join(
        f' xmlns:{name}="urn:oasis:names:tc:opendocument:xmlns:{name}:1.0"'
        for name in ("office", "text")
    )
    content = (
        f"<office:document-content{names}><office:body><office:text>{body}{text}</office:text>"
        "</office:body></office:document-content>"
    )
    more = {"META-INF/manifest.xml": manifest} if manifest else {}
    return zipped({"mimetype": MIMES["odt"], "content.xml": content, **more})


def zipped(parts: dict[str, str]) -> bytes:
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, text in parts.items():
            archive.writestr(name, text)
    return out.getvalue()


def document(name: str, data: bytes, **fields: Any) -> dict[str, Any]:
    """The entity of a saved document; :func:`with_documents` writes the file."""
    file = {
        "path": f"data/files/{name}",
        "size": len(data),
        "mime": MIMES.get(name.rpartition(".")[2]),
        "sha256": hashlib.sha256(data).hexdigest(),
    }
    return entity(name, **{"title": name, "kind": "file", "file": file, **fields})


def with_documents(storage: Path, project: str, documents: dict[str, bytes], **kwargs: Any) -> Path:
    """A finished capture of a project with these documents."""
    entities = [document(name, data) for name, data in documents.items()]
    path = capture(storage, project, entities, **kwargs)
    for name, data in documents.items():
        file = path / "data/files" / name
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_bytes(data)
    return path
