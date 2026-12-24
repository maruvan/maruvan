"""Measure how fast a search answers in a large storage (NFR-PERF-08).

It fills the index of a temporary storage with documents that no capture has: the length of a
message in a channel, words as rare and as common as those of a language, a thousand authors,
50 projects. Then it searches as the page of the interface does, with the facets: one word, two,
a phrase, a prefix, a field, a filter. Words are taken from the documents, so the common ones are
asked for more often, as people do; the 20 most common words of the language, which nobody looks
for alone, are left out.

    uv run python scripts/measure_search.py                       # 1 000 000: a minute, 1 GB
    uv run python scripts/measure_search.py --documents 5000000   # five minutes, 5 GB

It prints the time of each kind of search and exits with 1 when 95% of all of them take longer
than the limit of one second.
"""

from __future__ import annotations

import argparse
import itertools
import random
import statistics
import sys
import tempfile
import time
from collections.abc import Iterator
from pathlib import Path

from maruvan_core.query import tag
from maruvan_core.search import Filters, SearchIndex, find
from maruvan_core.storage import Storage

LIMIT_S = 1.0
VOCABULARY = 200_000
STOP_WORDS = 20
LENGTH = 40
TITLE = 4
PROJECTS = 50
AUTHORS = 1000
KINDS = ("message", "comment", "page", "file")
TYPES = ("image", "pdf", "document", "video")
BATCH = 20_000
EACH = 25
"""Searches of each kind."""


def word(rank: int) -> str:
    """A word that the stemmer leaves alone."""
    letters = "bcdfghjklm"
    return "z" + "".join(letters[int(digit)] for digit in str(rank))


def fill(index: SearchIndex, documents: int, rnd: random.Random) -> list[list[str]]:
    """Write the documents as `SearchIndex` would; a sample of their words."""
    db = index.db
    words = [word(rank) for rank in range(VOCABULARY)]
    weights = list(itertools.accumulate(1 / (rank + 10) ** 1.05 for rank in range(VOCABULARY)))
    groups = {
        ("default", f"project-{n}", kind, "telegram", file_type): 0
        for n in range(PROJECTS)
        for kind in KINDS
        for file_type in (TYPES if kind == "file" else ("",))
    }
    groups = {group: number for number, group in enumerate(groups, start=1)}
    sample = []
    db.execute("PRAGMA synchronous = OFF")
    db.execute("BEGIN")
    rows = ((number, *group) for group, number in groups.items())
    db.executemany("INSERT INTO groups VALUES (?, ?, ?, ?, ?, ?)", rows)
    names = [f"author {word(n)}" for n in range(AUTHORS)]
    db.executemany("INSERT INTO authors VALUES (?, ?)", enumerate(names))
    for n in range(PROJECTS):
        project = index.root / f"collections/default/projects/project-{n}"
        project.mkdir(parents=True)
        (project / "project.yaml").touch()
        db.execute(
            "INSERT INTO captures (rel, capture_id, collection, project, started_at, status, "
            "mtime_ns, entities, started) VALUES (?, ?, 'default', ?, '2026-01-01T00:00:00Z', "
            "'complete', 1, 0, ?)",
            (f"collections/default/projects/project-{n}/captures/c", f"cap_{n}", f"project-{n}", n),
        )
    for start in range(0, documents, BATCH):
        size = min(BATCH, documents - start)
        text = rnd.choices(words, cum_weights=weights, k=size * LENGTH)
        docs, facts, fts, places = [], [], [], []
        for at in range(size):
            doc = start + at + 1
            own = text[at * LENGTH : (at + 1) * LENGTH]
            title, body = " ".join(own[:TITLE]), " ".join(own[TITLE:])
            own_project, kind = rnd.randrange(PROJECTS), rnd.choice(KINDS)
            author = min(int(rnd.paretovariate(0.7)), AUTHORS) - 1
            file_type = rnd.choice(TYPES) if kind == "file" else ""
            group = ("default", f"project-{own_project}", kind, "telegram", file_type)
            row = (doc, group[1], kind, str(doc), "telegram", title, body, names[author])
            docs.append(row)
            at_ = rnd.randrange(1_200_000_000, 1_780_000_000)
            facts.append((doc, doc, groups[group], author, at_, own_project))
            tags = [tag("kind", kind), tag("site", f"s{own_project}.example.org")]
            tags += [tag("type", file_type)] if file_type else []
            fts.append(
                (
                    doc,
                    title,
                    f"{body} {names[author]}",
                    f"{title} {body}",
                    names[author],
                    " ".join(tags),
                )
            )
            places.append((f"collections/default/projects/project-{own_project}/captures/c", doc))
            if at % 1000 == 0:
                sample.append(own)
        db.executemany(
            "INSERT INTO docs (id, collection, project, kind, native_id, version, platform, title, "
            "text, author) VALUES (?, 'default', ?, ?, ?, x'00', ?, ?, ?, ?)",
            docs,
        )
        db.executemany("INSERT INTO facts VALUES (?, ?, ?, ?, ?, ?)", facts)
        db.executemany(
            "INSERT INTO fts (rowid, title, body, exact, author, tags) VALUES (?, ?, ?, ?, ?, ?)",
            fts,
        )
        db.executemany(
            "INSERT INTO occurrences (capture, entity_id, doc) VALUES (?, 'ent_' || ?2, ?2)", places
        )
    db.execute("COMMIT")
    return sample


def searches(sample: list[list[str]], rnd: random.Random) -> Iterator[tuple[str, str, Filters]]:
    """The kind of a search, its query and its filters."""
    common = {word(rank) for rank in range(STOP_WORDS)}
    texts = [[one for one in text if one not in common] for text in sample]
    texts = [text for text in texts if len(text) >= TITLE]
    for _ in range(EACH):
        a, b, c, d = (rnd.choice(rnd.choice(texts)) for _ in range(4))
        text = rnd.choice(texts)
        yield "a word", a, Filters()
        yield "two words of a text", f"{text[0]} {text[1]}", Filters()
        yield "one word or another", f"{b} OR {c}", Filters()
        phrase = rnd.choice(sample)
        yield "a phrase", f'"{phrase[6]} {phrase[7]}"', Filters()
        # a word without its ending: ten forms and some hundred longer words
        stem = next(one for one in [*rnd.choice(texts), word(4321)] if len(one) == 5)
        yield "the beginning of a word", f"{stem[:-1]}*", Filters()
        yield "a field and a word", f"type:pdf {a}", Filters()
        yield "a word of an author", f"author:{word(rnd.randrange(AUTHORS))} {b}", Filters()
        yield "a word in a project", c, Filters("default", f"project-{rnd.randrange(PROJECTS)}")
        yield "a word of a year", d, Filters(since="2025-01-01", until="2025-12-31")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--documents", type=int, default=1_000_000)
    documents = parser.parse_args().documents
    rnd = random.Random(1)
    with tempfile.TemporaryDirectory(prefix="maruvan-search-") as folder:
        storage = Storage(Path(folder))
        began = time.perf_counter()
        index = SearchIndex(storage)
        sample = fill(index, documents, rnd)
        size = index.path.stat().st_size
        index.close()
        print(f"{documents} documents, {size / 1e9:.1f} GB, {time.perf_counter() - began:.0f} s")
        times: dict[str, list[tuple[float, int, str]]] = {}
        for kind, query, filters in searches(sample, rnd):
            began = time.perf_counter()
            found = find(storage, query, filters, facets=True, sync=False)
            seconds = time.perf_counter() - began
            times.setdefault(kind, []).append((seconds, found.matches.total, query))
    for kind, each in times.items():
        slowest = max(each)
        middle = statistics.median(seconds for seconds, _, _ in each)
        print(
            f"{kind:24} median {middle * 1000:5.0f} ms, slowest {slowest[0] * 1000:5.0f} ms "
            f"({slowest[1]} results)"
        )
    everything = [seconds for each in times.values() for seconds, _, _ in each]
    p95 = statistics.quantiles(everything, n=20)[-1]
    print(f"{'all':24} p95 {p95:.2f} s, limit {LIMIT_S} s")
    return int(p95 > LIMIT_S)


if __name__ == "__main__":
    sys.exit(main())
