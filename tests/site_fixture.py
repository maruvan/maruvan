"""A capture of a blog through the REST API of WordPress, written into a storage without a run:
posts, pages in pages, categories in categories, tags, media, comments and as many plain posts
as a test wants. The normalizer of the strategy makes the entities, as in a real capture."""

from __future__ import annotations

import datetime as dt
import json
import tempfile
from collections.abc import Iterable
from pathlib import Path
from typing import Any

from channel_fixture import CAPTURE, PROJECT, png, tone, write_capture
from folder_fixture import pdf
from maruvan_core.normalize import CaptureReader, EntityIds
from maruvan_strategies.wordpress.entities import FILES, WordPressNormalizer

HOST = "blog.example.org"
HOME = f"https://{HOST}"
UPLOADS = "/wp-content/uploads/2024/05"
START = dt.datetime(2024, 5, 1, 9)
PLAIN = 1000
"""The number of the first plain post."""
TALK = 41
"""Comments of the post that has many."""
BODY = f"""
<h2>The lamp</h2>
<p>The <strong>lamp</strong> was lit at dusk, see <a href="{HOME}/2024/05/storm/?utm_source=x">the
storm</a>, <a href="{HOME}/about/">who we are</a>, <a href="https://example.com/tower">a tower</a>
and <a href="{HOME}/2024/05/lamp/#comment-41">the answer</a>.</p>
<figure><a href="{UPLOADS}/photo.png"><img src="{UPLOADS}/photo-150x150.png" alt="The tower"></a>
<figcaption>The tower <em>at dusk</em></figcaption></figure>
<p><a href="{HOME}/about/team/"><img src="{UPLOADS}/second.png" alt="Keepers"></a></p>
<p><a href="{UPLOADS}/report.pdf">The report</a></p>
<audio controls src="{UPLOADS}/horn.wav"></audio>
<img src="https://tracker.example.com/pixel.gif" alt="a counter">
<iframe src="https://video.example.com/embed/1"></iframe>
<script>alert(1)</script><p onclick="alert(2)">Oil: 12 l.</p>
<table><caption>Oil</caption><tr><th colspan="2">Year</th><th>Oil</th></tr>
<tr><td>May</td><td>June</td><td>12</td></tr></table>
<ol start="3"><li>third</li></ol>
"""


class Site:
    """What the API of the blog gives, and its media."""

    def __init__(self, plain: int = 0) -> None:
        self.files: dict[str, bytes] = {}
        self.rows: dict[str, list[dict[str, Any]]] = {name: [] for name in FILES}
        self.ids = EntityIds(CAPTURE)
        self._fill()
        for n in range(plain):
            self.post(
                PLAIN + n,
                f"Record {n}",
                f"<p>Record {n} of the keeper, number {n}.</p>",
                day=30 + n,
                author=1 + n % 2,
                categories=[5] if n % 3 == 0 else [],
                tags=[100 + n % 40] if n % 2 else [],
            )

    def id(self, kind: str, number: int | str) -> str:
        """The entity of a record; a term is ``category:3``."""
        return self.ids.of(kind, str(number))

    # --- records --------------------------------------------------------------------------

    def add(self, kind: str, number: int, **fields: Any) -> dict[str, Any]:
        row = {"id": number, **fields}
        self.rows[kind].append(row)
        return row

    def term(self, taxonomy: str, number: int, name: str, slug: str, parent: int = 0) -> None:
        self.add(
            "taxonomy",
            number,
            name=name,
            slug=slug,
            taxonomy=taxonomy,
            parent=parent,
            link=f"{HOME}/{taxonomy}/{slug}/",
        )

    def post(
        self, number: int, title: str, html: str, *, day: int | None = 0, **more: Any
    ) -> dict[str, Any]:
        kind = more.pop("kind", "post")
        slug = more.pop("slug", f"post-{number}")
        when = None if day is None else (START + dt.timedelta(days=day)).isoformat()
        place = "" if kind == "page" else "2024/05/"
        return self.add(
            kind,
            number,
            slug=slug,
            type=kind,
            link=more.pop("link", f"{HOME}/{place}{slug}/"),
            guid={"rendered": f"{HOME}/?p={number}"},
            title={"rendered": title},
            content={"rendered": html, "protected": more.pop("protected", False)},
            date_gmt=when,
            modified_gmt=more.pop("modified", when),
            **{"author": 1, "featured_media": 0, "parent": 0, **more},
        )

    def medium(
        self, number: int, name: str, data: bytes | None, mime: str, title: str, **more: Any
    ) -> None:
        path = f"{UPLOADS}/{name}"
        if data is not None:
            self.files[f"data/files{path}"] = data
        stem, _, end = name.rpartition(".")
        self.add(
            "media",
            number,
            title={"rendered": title},
            source_url=f"{HOME}{path}",
            link=f"{HOME}/{stem}/",
            mime_type=mime,
            media_type=mime.partition("/")[0],
            media_details={
                "sizes": {"thumbnail": {"source_url": f"{HOME}{UPLOADS}/{stem}-150x150.{end}"}}
            },
            **{
                "date_gmt": (START + dt.timedelta(days=number)).isoformat(),
                "author": 1,
                "post": 0,
                "alt_text": "",
                **more,
            },
        )

    def comment(
        self, number: int, post: int, author: str, html: str, *, parent: int = 0, minute: int = 0
    ) -> None:
        self.add(
            "comment",
            number,
            post=post,
            parent=parent,
            author=0,
            author_name=author,
            content={"rendered": html},
            date_gmt=(START + dt.timedelta(days=1, minutes=minute or number)).isoformat(),
            link=f"{HOME}/2024/05/lamp/#comment-{number}",
        )

    # --- the blog -------------------------------------------------------------------------

    def _fill(self) -> None:
        for number, name in ((1, "Anna Keeper"), (2, "Boris Light")):
            self.add("account", number, name=name, link=f"{HOME}/author/{number}/")
        self.term("category", 3, "News", "news")
        self.term("category", 4, "City", "city", parent=3)
        self.term("category", 5, "Storms", "storms")
        self.term("category", 6, "Nothing yet", "nothing")
        self.term("post_tag", 7, "lamp", "lamp")
        self.term("post_tag", 8, "lamp", "lamp-2")
        for n in range(40):
            self.term("post_tag", 100 + n, f"tag {n}", f"tag-{n}")
        self.medium(
            20,
            "photo.png",
            png(96, 64, (200, 120, 40)),
            "image/png",
            "The tower",
            post=10,
            alt_text="The tower at dusk",
            caption={"rendered": "<p>A photo of May</p>"},
        )
        self.medium(21, "report.pdf", pdf("Report"), "application/pdf", "The report", post=30)
        self.medium(22, "horn.wav", tone(), "audio/wav", "The horn")
        self.medium(23, "lost.png", None, "image/png", "A lost picture")
        self.medium(24, "second.png", png(48, 48, (40, 90, 200)), "image/png", "Keepers", post=10)
        self.post(
            10,
            "The lamp &#8212; first night",
            BODY,
            slug="lamp",
            modified="2024-05-03T09:00:00",
            featured_media=20,
            categories=[4],
            tags=[7],
            sticky=True,
            excerpt={"rendered": "<p>How the lamp was lit [&hellip;]</p>"},
        )
        self.post(
            11,
            "The storm",
            "<p>"
            + "Rain and wind all night. " * 40
            + "At four a schooner passed the reef.</p><p>Nobody was hurt.</p>",
            day=2,
            slug="storm",
            author=2,
            featured_media=24,
            categories=[3, 5],
            tags=[7, 8],
        )
        self.post(12, "Behind a password", "", day=3, protected=True, categories=[3])
        self.post(13, "No date", "<p>Found in a drawer.</p>", day=None, author=9)
        self.post(14, "A long talk", "<p>What do you think?</p>", day=5)
        page = {"kind": "page", "day": 0}
        self.post(30, "About", "<p>We keep the light.</p>", slug="about", menu_order=2, **page)
        self.post(31, "Team", "<p>Anna and Boris.</p>", slug="about/team", parent=30, **page)
        self.post(32, "History", "<p>Since 1901.</p>", slug="about/team/history", parent=31, **page)
        self.post(33, "Contacts", "<p>By the sea.</p>", slug="contacts", menu_order=1, **page)
        self.comment(40, 10, "Ivan", "<p>Thank <b>you</b>!<script>x()</script></p>")
        self.comment(42, 10, "Olga", "<p>Is it still there?</p>")
        self.comment(41, 10, "Anna Keeper", "<p>Welcome</p>", parent=40, minute=90)
        for n in range(TALK):
            self.comment(200 + n, 14, f"Guest {n}", f"<p>Opinion {n}</p>")

    def entities(self) -> list[dict[str, Any]]:
        with tempfile.TemporaryDirectory() as folder:
            data = Path(folder) / "data"
            raw = data / "raw/wparc" / HOST / "data"
            raw.mkdir(parents=True)
            for path, content in self.files.items():
                (Path(folder) / path).parent.mkdir(parents=True, exist_ok=True)
                (Path(folder) / path).write_bytes(content)
            for kind, rows in self.rows.items():
                with (raw / FILES[kind][0]).open("w", encoding="utf-8") as fh:
                    fh.writelines(json.dumps(row, ensure_ascii=False) + "\n" for row in rows)
            reader = CaptureReader(
                data=data, capture_id=CAPTURE, project_id=PROJECT, url=HOME, ids=self.ids, tmp=data
            )
            return list(WordPressNormalizer().normalize(reader))

    def write(self, storage: Path, *, entities: Iterable[dict[str, Any]] | None = None) -> Path:
        """Write the capture and put it into the catalog."""
        return write_capture(
            storage,
            self.files,
            self.entities() if entities is None else entities,
            url=HOME,
            resource_type="website.wordpress",
            strategy="cms.wordpress.api",
        )
