"""The pages of a feed in their order, and the entries of all of them, each once (ADR-0058).

The strategy reads a page and asks :class:`Reading` which one comes next; the normalizer gives it
the saved pages again. Both get the same entries from it.
"""

from __future__ import annotations

from .document import Document, Entry

PAGE_MIME = "application/xml"
FOLDER = "raw/feed"
PAGES = f"{FOLDER}/pages.jsonl"
MEDIA = f"{FOLDER}/media.jsonl"


def page_file(number: int) -> str:
    return f"{FOLDER}/page-{number:04}.xml"


class Reading:
    """What was read of a feed."""

    def __init__(self, max_entries: int | None = None) -> None:
        self.max_entries = max_entries
        self.pages = 0
        self.entries = 0
        self.full = False
        """``max_entries`` left entries out."""
        self._seen: set[str] = set()
        self._addresses: set[str] = set()
        self._older: str | None = None

    def add(self, url: str, document: Document) -> list[Entry]:
        """The entries of a page that no page before it has. ``url`` is the address that the page
        was asked for."""
        self.pages += 1
        self._addresses.add(url)
        new = []
        for entry in _latest(document.entries):
            if entry.native_id in self._seen:
                continue
            if self.entries == self.max_entries:
                self.full = True
                break
            self._seen.add(entry.native_id)
            self.entries += 1
            new.append(entry)
        # a page with nothing new: a server that gives one page at every address has no end
        self._older = document.older if new or self.full else None
        return new

    @property
    def next_page(self) -> str | None:
        """The address of the page to read next."""
        if self._older is None or self._older in self._addresses:
            return None
        if self.entries == self.max_entries:
            self.full = True  # what that page has is left out
        return None if self.full else self._older


def _latest(entries: list[Entry]) -> list[Entry]:
    """Atom may have several versions of an entry: the last one counts, in the first place."""
    found: dict[str, Entry] = {}
    for entry in entries:
        other = found.get(entry.native_id)
        if other is None or (entry.edited_at or "") > (other.edited_at or ""):
            found[entry.native_id] = entry
    return list(found.values())


__all__ = ["MEDIA", "PAGES", "PAGE_MIME", "Reading", "page_file"]
