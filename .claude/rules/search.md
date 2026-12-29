---
paths:
  - "packages/maruvan-core/src/maruvan_core/search.py"
  - "packages/maruvan-core/src/maruvan_core/query.py"
  - "packages/maruvan-core/src/maruvan_core/file_types.py"
  - "packages/maruvan-core/src/maruvan_core/doctext.py"
  - "scripts/measure_search.py"
  - "tests/test_search*.py"
  - "tests/test_doctext.py"
  - "tests/search_fixture.py"
  - "tests/documents_fixture.py"
---

# Search

## The index

`search.py`: the search index (ADR-0030), SQLite FTS5 in `<storage>/search/` (in the user cache for
a read-only storage), brought up to date with the finished captures by every first page of
`maruvan search` and the MCP tools `search` and `get_entity`, rebuilt in place by `maruvan reindex`.

## Queries, filters and facets

`query.py` has the syntax of a query (ADR-0045): `author:`, `site:` and `type:` are words of the
column `tags`; `file_types.py` says what a file is. Filters and facets read only the numbers of
`facts`; the facets are counted by `groups`. A change of the tables raises `SCHEMA_VERSION` and goes
into `scripts/measure_search.py` too. Tests in `tests/test_search_facets.py`.

## The text of documents

`doctext.py` (ADR-0046) reads the text of PDF, DOCX, ODT and text files in a child process with
limits (`TextReader`); `files` has the documents of the index, `texts` what was read, by SHA-256.
`read_documents` adds them after the captures, one short transaction for each, with the index closed
while it reads. A change of what a reader gives raises `READER`. Tests in `tests/test_doctext.py`
and `tests/test_search_documents.py` use `tests/documents_fixture.py`.
