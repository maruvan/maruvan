# Writing a strategy

[Русская версия](../ru/development/writing-a-strategy.md)

A *strategy* is one way to save one kind of resource: a website by HTTP crawl, a wiki
through its API, a public S3 bucket by listing. Built-in strategies live in
`packages/maruvan-strategies/`. A third-party strategy is the same kind of class in its own
Python distribution. Both are found through the `maruvan.strategies` entry point group.

This page walks through the plugin API with the real `file.http` strategy
(`packages/maruvan-strategies/src/maruvan_strategies/file_http.py`) as the example.

> The plugin API is version `0.3` (`maruvan_core.plugin_api.PLUGIN_API_VERSION`). It will
> change before 1.0. Name the version your plugin is written for in `plugin_api`: Maruvan
> loads plugins for `0.1` (`OLDEST_PLUGIN_API`) to `0.3` and disables the others with the
> reason, which `maruvan plugins list` shows (FR-PLG-02). Pin `maruvan-core` in a
> third-party plugin and expect to follow changes.

Before you write code, check the [strategy catalog](../03-strategies.md) (in Russian): it
may already specify the strategy you need, with its resource type, options and output.

## The shape of a strategy

The core expects a class that satisfies the `Strategy` protocol from
`maruvan_core.plugin_api`. It has class attributes, an options model and three methods.

```python
from typing import Any, ClassVar, Literal

from pydantic import BaseModel, ByteSize, ConfigDict, Field

from maruvan_core.context import JobContext
from maruvan_core.plugin_api import (
    Assessment,
    Capability,
    Produces,
    Rating,
    ResourceCandidate,
    RunOutput,
)


class FileHttpOptions(BaseModel):
    model_config = ConfigDict(extra="forbid")

    max_bytes: ByteSize | None = Field(default=None, description="Refuse files larger than this.")
    payload_policy: Literal["auto", "files-only", "warc-only", "both"] = "auto"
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
    plugin_api: ClassVar[str] = "0.3"
    permissions: ClassVar[frozenset[str]] = frozenset({"network", "credentials:client_cert"})
    produces: ClassVar[Produces] = Produces(
        kinds=frozenset({"file"}),
        platform=None,
        extra_schema="urn:maruvan:schema:extra:file.http:1.0",
    )
    Options: ClassVar[type[BaseModel]] = FileHttpOptions

    def assess(self, candidate: ResourceCandidate) -> Assessment: ...

    async def estimate(
        self, ctx: JobContext, candidate: ResourceCandidate, options: BaseModel
    ) -> dict[str, Any]: ...

    async def run(
        self, ctx: JobContext, candidate: ResourceCandidate, options: BaseModel
    ) -> RunOutput: ...
```

### Class attributes

| Attribute | Meaning |
|---|---|
| `id` | Dotted lowercase id, `<family>.<platform>.<method>` style: `web.site.http`, `wiki.mediawiki.api`, `storage.s3.public`. It must match `^[a-z0-9_]+(\.[a-z0-9_]+)+$` (the `describe` schema). Projects refer to it in `strategy.id` |
| `version` | Version of the strategy, recorded in `maruvan.json` and in WARC `warcinfo`. The project field `strategy.version` is accepted by the schema but not checked yet |
| `title`, `description` | Human texts in Russian (`ru`) and English (`en`). The English ones go into the [strategy reference](../reference/strategies.md), the Russian ones into [its translation](../ru/reference/strategies.md) |
| `pros`, `cons` | Optional: what always speaks for and against the strategy, as lists by language: `{"ru": ("…",), "en": ("…",)}`, with the same texts in the same order (FR-STR-15). The choice card, `detect`, `describe` and the strategy reference show them. Built-in strategies need both languages (`tests/test_strategy_ranking.py`) |
| `resource_types` | Resource types the strategy can save. A type also covers its subtypes: `website` applies to `website.wordpress` |
| `capabilities` | A subset of `Capability`: `resumable`, `incremental`, `warc_output`, `evidence_mode`, `needs_auth`, `needs_browser`, `needs_docker`. Declare only what the strategy really does: `resumable` changes how the runner treats an interrupted capture, and `incremental` promises that a run with `ctx.previous.incremental` saves nothing again that did not change, see [below](#an-incremental-capture) |
| `experimental` | `True` when options or output may still change |
| `requires` | Hard dependencies: `browser` (Playwright and a browser, as in `web.page.browser`) or `tool:NAME` (an external tool). Without a required tool the strategy is shown as unavailable in `describe` and `maruvan run` refuses it with exit code 4 |
| `optional_requires` | Optional, not part of the `Strategy` protocol: tools used when they are installed, such as `("tool:readpst",)` of `import.mail` |
| `plugin_api` | The plugin API the strategy is written for, such as `"0.3"`. Without it the strategy counts as written for `0.1` (FR-PLG-02) |
| `permissions` | What the strategy does: `network`, `browser`, `docker`, and `credentials:KIND` for each kind of credentials it uses (`browser_profile`, `client_cert`, `cookies`, `app_password`, `api_key`, `telegram`). A project that lists credentials of an undeclared kind is refused, and `ctx.credentials` refuses them too (FR-PLG-04). Without the attribute: `network` only. An offline import declares `frozenset()` (FR-PLG-03) |
| `adjustable_options` | Optional, for a `resumable` strategy: the names of the options an interrupted capture can be resumed with a new value of, such as its size limits (FR-JOB-17). A change of any other option makes the next run keep the interrupted capture as `.abandoned` and start a new one. Declare only options the strategy reads again in every run and that do not change what is already saved; `describe` and the strategy reference list them |
| `checks_source` | Optional, for a `resumable` strategy: `True` lets an interrupted capture go on when the address in the project changed, such as that of a chat with a new name (FR-JOB-06). Without it another address makes the next run keep the interrupted capture as `.abandoned` and start a new one. Declare it only if `run` of a resumed capture compares the source with the one it was begun with, by something no other source has, and raises when it is another one. Other `credentials` stop the run in any case: the core compares them |
| `produces` | What the strategy writes (below). Optional in the protocol, required for built-in strategies |
| `Options` | A pydantic model of the options (below) |

### What the strategy writes: `produces`

`produces` lets a viewer or a script read a capture without knowing the strategy's code
([ADR-0024](../adr/0024-data-schemas.md)). `Produces` (`maruvan_core.plugin_api`) has:

- `kinds` — the entity kinds the strategy writes;
- `platform` — `platform` of its entities, `None` for the open web;
- `extra_schema` — `$id` of the JSON Schema of `extra`, with one definition per kind in
  `$defs`. A built-in strategy adds
  `schemas/src/maruvan_schemas/json/extra/<strategy id>-1.0.schema.json`; a plugin
  publishes its own schema under its own id;
- `formats` — `ArtifactFormat(pattern, schema, description)` for each raw file whose
  structure its MIME type does not tell, such as `raw/telegram/messages.jsonl`. The pattern
  is a path under `data/`, where `*` also matches `/`. A built-in format gets an id from
  `maruvan_strategies.formats.format_id` and a row in the table of
  [schemas of the data](../concepts/capture-package.md#schemas-of-the-data).

The runner writes the ids into `schema` and `extra_schema` of the artifacts in
`maruvan.json`, and `describe` shows `produces`. Every capture a test finalizes is checked
against it (`tests/capture_contract.py`): an undeclared kind, a field of `extra` missing
from the schema, or a raw file without its declared schema fails the test. A new field
therefore means a change of the schema: a minor change adds a field, a breaking one gets a
new version.

### Options

`Options` is a pydantic model. Its JSON Schema (`Options.model_json_schema()`) becomes the
`options_schema` of the strategy in `maruvan describe --json`, and `maruvan project
validate` checks `strategy.options` of a project against it.

- Set `model_config = ConfigDict(extra="forbid")`, so a misspelled option is an error.
- Give every option a default, so an empty `strategy.options` works.
- Give options a `description`: it is shown to users and agents and printed in the strategy
  reference.
- Use `pydantic.ByteSize` for sizes (accepts `500MB`) and existing option names where they
  fit: `max_file_bytes`, `max_pages`, `max_bytes`, `max_duration`, `include`, `exclude`,
  `skip_types`, `accept_types`, `payload_policy`, `payload_threshold`.

### `assess`

```python
def assess(self, candidate: ResourceCandidate) -> Assessment:
    if candidate.resource_type != "file" and candidate.scope != "file":
        return Assessment(applicable=False)
    size = candidate.estimate.get("bytes")
    return Assessment(
        applicable=True,
        rating=Rating(completeness=1, speed=1, reliability=0.9),
        estimate={"requests": 1, **({"bytes": size} if isinstance(size, int) else {})},
    )
```

Detection calls `assess` for every candidate whose `resource_type` matches one of the
strategy's `resource_types`. It runs without network. Return an `Assessment` with:

- `applicable`;
- `rating` — a `Rating` with `completeness`, `speed`, `access` and `reliability`, each from
  0 to 1 (FR-STR-04). The score is their weighted sum (`RATING_WEIGHTS`), and the best score
  is recommended. For `access` use `NEEDS_NOTHING` (the default), `NEEDS_INSTALL` when a
  tool, a library or a browser is missing on this computer, `NEEDS_ACCOUNT` when the source
  asks for an account or a key, and 0 when the source is closed to the strategy. A strategy
  without a rating gives a `score` from 0 to 1 itself, as in API 0.1;
- `pros`, `cons` and `warnings` — what depends on this candidate, shown after the `pros` and
  `cons` of the class. A text is `{"ru": "…", "en": "…"}`, or a string in one language.
  The other languages of the interface have their translations by the English text in
  `maruvan_core/locales/`: a built-in strategy needs them there (`tests/test_languages.py`), a
  plugin may put `"fr"` or another language into its own text;
- `estimate` — what detection already knows, with `requests` counted from it (FR-STR-16).
  Leave out what is unknown. The core adds `duration_s`: the requests at the per-host rate
  and the known `bytes` at 5 MB/s; give your own when something else sets the pace;
- `requires`, when known.

A specific strategy should rate higher than a generic one for its own resource type, so
that `--policy recommended` picks it. Compare the scores with `maruvan detect URL --json`.

### `estimate`

`maruvan run --dry-run` calls `estimate`. It may make light requests through `ctx.http`
and returns a plan: what will be requested, the expected size, warnings. It must not write
artifacts: in a dry run `ctx.package` is `None` and `ctx.require_package()` raises.

`file.http` sends one `HEAD` request and returns the final URL, redirects, content type,
file name, an estimate (`requests`, `bytes`) and warnings such as "size is unknown".

### `run`

`run` does the work. It writes payload through `ctx.package`, records HTTP through
`ctx.http`, reports progress through `ctx.events` and returns a `RunOutput`.

The `file.http` run, shortened:

```python
async def run(self, ctx: JobContext, candidate: ResourceCandidate, options: BaseModel) -> RunOutput:
    opts = FileHttpOptions.model_validate(options.model_dump())
    package = ctx.require_package()
    recorder = ctx.start_warc("api", prefix="file")       # WARC files in data/api/
    part = package.tmp / "file.http/body.part"           # kept between runs
    exchange = await ctx.http.download(candidate.canonical_url, max_bytes=..., part=part)
    ...
    relpath = f"files/{name}"
    package.save_file(relpath, exchange.body_path)       # data/files/<name>
    package.register(relpath, "file", mime, sha256=exchange.sha256)
    recorder.write_exchange(method="GET", url=exchange.url, ...)
    ...
    return RunOutput(
        entities=[entity],
        stats={"entities": {"file": 1}, "bytes": exchange.size, "errors": 0},
        coverage={"complete": True, "payload_policy": policy},
    )
```

## The job context

`JobContext` (`maruvan_core.context`) is everything a strategy gets from the runner:

| Field or method | Use |
|---|---|
| `http` | `HttpSession`: requests with retries, `Retry-After`, the project's proxy, timeouts, User-Agent, extra headers, client certificates and the cookies of a login. A strategy that follows links must not open those that log out: `http.has_login(url)` and `maruvan_core.cookies.ends_session(url)` tell. `download(url, max_bytes=…, part=…)` saves a body to a temporary file, or to `part` to keep it between runs, continues a broken body with `Range` and returns an `Exchange` with `sha256`, `size`, `body_path` and `parts` (the responses a continued body was joined from, already recorded in WARC; empty for one response); `capture(url, …)` is one crawl request where any status is a result; `head(url)` and `fetch(url)` are unrecorded helpers for estimates |
| `start_warc(subdir, prefix)` | Opens a `WarcRecorder` in `data/<subdir>/` and attaches it to `http`, so exchanges are recorded. Use `"api"` for API and protocol strategies and `"web/archive"` for web captures in the WACZ layout. On resume it first repairs a broken last record. It raises `WriteFailed` when no file can be written there, so call it before the first request |
| `recorder` | The open `WarcRecorder`: `write_exchange`, `write_revisit`, `write_metadata`, `write_resource`, `write_request_and_metadata`. Secret headers are masked according to `masked_headers` |
| `package` / `require_package()` | The `PackageWriter`. `package.path("files/a.pdf")` gives an absolute path inside `data/` and refuses paths that escape it and names that a manifest cannot hold (a Unicode line separator, white space at the end, FR-STO-05); make a name from a source safe with `safe_filename` (`maruvan_strategies/file_http.py`) and keep the original in the `title` of the entity; `package.register(relpath, role, mime)` sets the role and MIME type of an artifact in the manifest, and a resumed capture still knows them. Save a downloaded file with `package.save_file(relpath, content)`, which copies a file or writes the chunks that you give, or with `package.move_file(relpath, source)`: when the disk is full or the path is too long, they raise `WriteFailed` and leave no file that was cut. Give `register` `sha256=` when the file is complete: a file that an earlier capture has too then gives its space back at once ([shared files](../reference/storage-and-environment.md#files-that-captures-share)), not only at the end. `package.in_earlier(sha256, size)` says whether one has it; `package.tmp` is a working folder for state, removed at the end |
| `events` | The `Emitter`: `progress(phase, done=, total=, bytes_=, current=)`, `warning(message)`, `wait(seconds, message)`, `emit("log", level="info" or "debug", message=…)`. Report progress when work advances; while the strategy says nothing, the runner repeats its last progress every 2 seconds (FR-STR-17), so a long download needs no timer of its own. Announce pauses with `wait` |
| `resume` | `True` when the runner reopened an interrupted capture: load your state from `package.tmp` and continue |
| `credentials` | Only the credentials the project lists: `browser_profile(ref)`, `client_certs()`, `telegram_session(ref)`, `app_password(ref, host)`, `api_key(ref, host)`. A reference that the project does not list is refused. `host` is the site you send the secret to, by default the one of `target.url`; it is refused unless the user bound the secret to that site |
| `network` | The project's `network` section, for settings such as `per_host_rps` and `robots_policy` |
| `pace(url, interval)` | Wait for the turn of the host of `url` before a request: at most one request every `interval` seconds (`1 / per_host_rps`, or a `Crawl-delay`) to that host from all of Maruvan on the computer, shared with other captures and processes through `pacer` (FR-NET-15) |
| `maruvan_core.bandwidth.shared()` | The [bandwidth limit](../guides/large-captures.md#leave-some-of-the-line-free) of the user (since 0.7, FR-NET-07). Requests of `http` and external tools that read the proxy variables are counted already; a strategy with a connection of its own calls `await shared().take(len(data))` after each read |
| `disk_guard` | Pauses the job while the disk of the package is below its reserve (FR-JOB-09). Requests of `http` and external tools wait on it already; a strategy that writes much without them, such as an import, can `await ctx.disk_guard.wait()` between files |
| `previous` | What the captures before this one saw: `previous.known()` gives `(kind, native_id)` of what may still be there, see [below](#what-a-strategy-checked); `previous.incremental` and `previous.saved(kinds)` are for an [incremental capture](#an-incremental-capture). Empty in a dry run and for a capture outside a storage |
| `project_dir` | Folder of the project file: resolve relative paths in options against it |
| `project_id`, `capture_id` | Ids for entities and `raw_ref` |

Never print. Emit `log` events instead; the CLI decides what people see.

### A strategy of several steps

A strategy may do the work of two in one capture (FR-STR-10,
[ADR-0064](../adr/0064-combined-strategies.md)): `cms.wordpress.hybrid` reads the API and then saves the
pages that it named.

- Call `ctx.end_step()` when the files of a step are complete. It closes the WARC files of the step, and the
  next step opens its own. A capture with a finished step is kept as partial when a later step is refused.
- Decide which step makes the entities. Two entities of one thing are two results in the search.
- `maruvan_strategies.web_copy` saves a list of pages with their pictures and styles, with the limits, the
  rate and the robots policy of `web.site.http`: `listed_crawl` makes the crawl, `joined` puts the two results
  together, and `web_copy_of` gives the address that shows a page.

## What a strategy returns

`RunOutput` (`maruvan_core.plugin_api`):

| Field | Meaning |
|---|---|
| `entities` | Normalized entities. A list, or a generator when there are too many to keep in memory: the runner writes them to `data/normalized/entities.jsonl.gz` as they come |
| `stats` | Counters for the manifest. `requests` is added to the HTTP request count, for protocols the session does not see (FTP commands) |
| `coverage` | What was saved and what was not; `{"complete": True}` by default. Put `stopped_by` and similar facts here, and the [areas that were checked](#what-a-strategy-checked) |
| `checked` | The objects that the source named and the strategy did not save, a list or a generator; see [below](#what-a-strategy-checked). `None`: the strategy does not report it |
| `parent_capture_id`, `mode` | For a capture that continues an earlier one: its id, and `incremental` when what did not change is not in the capture |
| `status` | `complete` or `partial`. A partial capture exits with code 3 |
| `exit_code`, `message` | A specific exit code and message, such as `ExitCode.INVALID` when `file.http` finds a sha256 mismatch |
| `robots_policy` | The `robots.txt` policy applied, or `None` when it does not apply (recorded as `n/a`) |
| `software`, `environment` | Extra tools (a browser and its version) and environment facts for the manifest |

Each entity must validate against the
[`entity` schema](../../schemas/src/maruvan_schemas/json/entity-1.0.schema.json). Required
fields: `id` (`maruvan_core.ids.new_id("ent")`), `project_id`, `kind` (one of `page`,
`post`, `message`, `comment`, `media`, `file`, `folder`, `account`, `channel`, `video`,
`playlist`, `taxonomy`), `native_id`, `raw_ref` (`capture_id`, `artifact`, `locator` —
where in the source layer the entity comes from), `first_seen_capture_id`,
`last_seen_capture_id` and `content_hash`. URLs in entities go through
`maruvan_core.warc.mask_url`.

Since 0.4, a file that is only in a WARC record has `file: null`. The search and the file viewer
read it from there when `kind` is `file`, `raw_ref` names the WARC file and the record (`offset:N` or a
`WARC-Record-ID`), and `content_hash` is `sha256:` with the SHA-256 of the recorded body.

### What a strategy checked

Since plugin API `0.3` a strategy can say what it checked besides what it saved. Without that,
Maruvan shows what is new and changed, but never what is deleted (FR-VER-05,
[ADR-0049](../adr/0049-versions-and-deletions.md), in Russian). A strategy only reports what it
saw; the core draws the conclusions by comparing the captures of the project.

```python
return RunOutput(
    entities=entities,
    checked=[
        {"kind": "file", "native_id": "pub/big.iso", "state": "present", "reason": "max_file_bytes"},
        {"kind": "file", "native_id": "pub/old.txt", "state": "gone", "reason": "404"},
    ],
    coverage={
        "complete": True,
        "checked": [
            {"kinds": ["file", "folder"], "of": "pub/", "by": "listing", "except": ["pub/private/"]}
        ],
    },
)
```

- Give a line of `checked` for every object that the source named and you did not save:
  `present` when it is there, `same` when the source confirmed that it did not change since an earlier
  capture (named in `capture`), `gone` when the source answered that it does not exist (`404`, `410`). An answer that proves nothing,
  such as `403`, `500` or a timeout, gets no line.
- Name an area in `coverage["checked"]` only when you read it to its end. A known object of
  these kinds that is neither among the entities nor in `checked` counts as deleted. List the
  branches that could not be read in `except`; leave a list that a limit cut short out.
- `of` is the `native_id` of the root; the objects below it are found through `parent_id`, or by
  the start of their `native_id` when the root ends in `/`. Without `of` the area is the whole
  address of the project. `by: range` has `from` and `to`, and the object N is named `of/N`.
- When neither the `native_id` nor an entity tells where an object of `checked` belongs, name its
  folder or page: `"parent": {"kind": "page", "native_id": "12"}`.
- When an option makes the project read only a part of the address, such as some namespaces of a
  wiki, say so in an area without `of`: `"only": {"namespaces": ["0", "14"]}`, with every value as a
  text. Only what was seen with the same choice or a smaller one can be gone. When such a list was not
  read to its end, give the area with `by: part`: it proves nothing, and tells the choice.
- When a list of the source does not prove that something is gone, because it leaves items out without
  saying so, claim no area and ask the source about each known object that you did not find.
  `ctx.previous.known()` gives them: those that your strategy saw at this address with no more
  rights than now. Read it in a thread (`asyncio.to_thread`), because it may compare earlier captures
  first, and go on without it when it raises `HistoryUnavailable`. `cms.wordpress.api`, `telegram.*` and
  `web.site.http` work this way.
- `coverage["checked"]` may be an empty list: no area was read as a whole, but `checked` names all that is
  known and was not saved. Set it to `None` when some of that has no line; the lines still count.
- `checked` may be a generator. When a line or an area is wrong, the run warns and the capture
  shows no deletions.

### An incremental capture

With `maruvan run --incremental` a strategy that declares the capability `incremental` does not save again
what earlier captures have (FR-VER-02, FR-VER-08). The runner finds those captures and checks that they are
whole; when they are not, `ctx.previous.incremental` is `False` and the capture is full.

```python
earlier = {}
for capture_id, entity, whole in ctx.previous.saved(("file",)):  # the newest version first
    earlier.setdefault(entity["native_id"], (capture_id, entity, whole))
...
if whole and entity["extra"]["etag"] == listed.etag:
    checked.append(
        {"kind": "file", "native_id": native_id, "state": "same", "capture": capture_id,
         "title": listed.name, "size": listed.size}
    )
...
return RunOutput(
    entities=entities,
    checked=checked,
    parent_capture_id=ctx.previous.parent,
    mode=ctx.previous.mode,
)
```

- Compare only with the newest version of an object, and only when its content is `whole`: what is
  missing, damaged or cut short has to be saved again.
- Compare what proves the version: a checksum, an ETag, or the size with the time of the change. What the
  source does not say is not the same. Put the path in when the `native_id` stays after a move.
- A line `same` needs `capture`. `title`, `url`, `size`, `created_at` and `edited_at` say what the source
  gives now; they let people read the capture when the earlier one is not here.
- Folders and other objects without content are saved in every capture.
- Keep the versions on the disk when there may be many: the file strategies share `Unchanged` of
  `maruvan_strategies/unchanged.py`, which does this and survives a resume.
- A source without a list can be asked for each object with the version that is known: `web.site.http` sends
  `If-None-Match` and `If-Modified-Since` and takes a 304 for the content of the earlier capture
  (`maruvan_strategies/site_unchanged.py`). When that content cannot be read, ask again without them.
- An object with a history is saved whole when it changed, so nobody has to put its versions together from
  several captures. The `wiki.*` strategies compare everything that the entity says of a page before they ask
  for its old versions (`maruvan_strategies/wiki/unchanged.py`).
- A new object inside one that did not change, such as an attachment of a page, gets as `parent_id` the id
  that the other would have in this capture: `capture.ids.of(kind, native_id)`. The core finds it. The same
  goes for `thread_id`, `reply_to_id`, `author.entity_id` and `attachments`.
- When a source gives everything in one list, compare the entities: `cms.wordpress.api` makes them all and
  leaves out those that a reader could not tell from the earlier ones
  (`maruvan_strategies/wordpress/unchanged.py`). Leave out of the comparison what changes by itself.
- A strategy with an option `incremental` of its own, as `telegram.channel.mtproto`, decides by that option;
  the runner does not ask it for an incremental capture.

## A normalizer

A normalizer builds the entities of a finished capture again from its raw files, for
[`maruvan normalize`](../reference/cli.md#maruvan-normalize) (FR-ENT-07,
[ADR-0036](../adr/0036-normalizers.md), in Russian). Write one with the strategy:

```python
class ExampleNormalizer:
    id = "example.forum"
    version = "1.0"
    plugin_api = "0.3"
    handles = frozenset({"example.forum"})  # ids of the strategies whose captures it reads

    def normalize(self, capture: CaptureReader) -> Iterator[dict[str, Any]]:
        for line, post in capture.rows("api/posts.jsonl"):
            native_id = str(post["id"])
            yield {
                "id": capture.ids.of("post", native_id),
                "project_id": capture.project_id,
                "kind": "post",
                "native_id": native_id,
                "raw_ref": capture.raw_ref("api/posts.jsonl", f"line:{line}"),
                # url, title, text, content_hash…
            }
```

`CaptureReader` (`maruvan_core.normalize`) gives the raw files (`path`, `json`, `rows`,
`file_info`, `artifacts`), the `options` and the `manifest` of the capture, and a folder
`tmp`. The rules:

- The result depends on the package only: no requests, no current time, no random values.
- Every id comes from `capture.ids.of(kind, native_id)`, also the ids in links between
  entities (`parent_id`, `media_ids`). It gives an entity the id it has in the package, so
  annotations stay with it. When several entities of a capture share a `native_id`, pass
  their number, from 0, as `nth`.
- Yield entities in the order of the capture, and do not keep a large capture in memory.
- A damaged raw file is an error, not a shorter list of entities. `sound(name)` gives the path
  of a file after comparing it with the SHA-256 of the manifest.

A strategy that has written its raw files can build its own entities with the same code, so
that the two never differ:
`RunOutput(entities=ExampleNormalizer().normalize(CaptureReader.running(ctx, url)))`. The
`wiki.*`, `telegram.*` and `cms.wordpress.api` strategies do so. A strategy that saves files
builds its entities as it goes, because a second pass over the WARC files of a large capture
costs too much. It shares the functions that make an entity with its normalizer
(`s3/entities.py`).

When the raw layer is WARC, `WarcIndex` (`maruvan_core.warcindex`) finds its records:

```python
with WarcIndex(capture) as index:
    listing = index.answer("https://example.org/api/files")  # after redirects
    if listing is not None and listing.ok:
        document = json.loads(index.body(listing))
```

An answer whose body is only in `data/files/` (`payload_policy: files-only`) looks the same
as one with its body in WARC. Of several records of a URL the last one counts: a resumed
capture may have fetched it twice. Look for the answers you need instead of repeating the
crawl, or a capture made by an older version, which sent other requests, cannot be read. A
record does not have the name of the copy in `data/files/`: `SavedFiles`
(`maruvan_strategies/saved_files.py`) finds it.

The raw layer must hold all that the entities say. What only the moment of capture knows,
such as the text on the screen or a file name that was made safe, goes into a small JSON
Lines file under `data/raw/`, with a [format](../concepts/capture-package.md) of its own:
`web.page.browser`, `import.mail` and `import.google.takeout` do so. If a released version of
the strategy did not write that file, `capture.package_entities()` gives the entities of the
package, and the normalizer makes the missing lines from them.

## Errors and exit codes

Raise the exceptions of `maruvan_core.errors`; the CLI maps them to exit codes:

| Exception | Exit code |
|---|---|
| `UsageError` | 2 `usage` — wrong options or a choice the user must make |
| `AccessDenied` | 4 `needs_access` — login or access needed |
| `ConflictError` | 6 `conflict` |
| `Blocked` | 7 `blocked` — the source rate limits or blocks |
| `QuotaExceeded` | 7 `blocked` — the quota of an API is used up (a kind of `Blocked`, class `quota`) |
| `Unavailable` | 8 `unavailable` — deleted, not found, closed |
| `Unreachable` | 8 `unavailable` — no connection to the server (class `unreachable`) |
| `ConnectionLost` | 1 `error` — an answer broke off or did not come in time (class `network`) |
| `MaruvanError` | 1 `error` |

An expected error (`MaruvanError` and subclasses) discards a new capture. `Blocked`, an
interruption or an unexpected exception keeps the `.partial` capture of a `resumable`
strategy for the next run. When the very first request is refused there is nothing to keep:
set `nothing_saved` of the `Blocked` error. The other expected errors are the other way round: one that comes in
the middle, such as a login that ends, a source that is not there any more or a list that is refused with HTTP 4xx,
keeps the capture when the strategy sets `nothing_saved` of the error to `False`. Do it for every error that leaves
`run` once something is saved.

A resumed capture stays whatever the error is: a failure of this run says nothing about what an earlier one
saved. Only a `Blocked` with `nothing_saved` discards it, so set that only when no run has saved anything.

`ctx.http` repeats a request whose answer breaks off, also in its body, and then raises
`ConnectionLost` or `Unreachable`, never an error of httpx. The runner keeps the `.partial`
capture on them too, unless a new capture got no answer at all. A strategy that speaks another
protocol raises them itself and sets their `nothing_saved`, as `storage.ftp` and `telegram.channel.mtproto` do. Do not take `ConnectionLost`
for a wrong address or a wrong option. When one item of many never comes whole, leave it out
and go on, or it stops every run at the same place.

`WriteFailed` (`maruvan_core.writing`) means that a file of the capture cannot be written: the disk
is full, or the path is too long. It is neither a `MaruvanError` nor an `OSError`, so that nobody
takes it for a failure of one page. The recorder, `ctx.http`, `package.save_file` and
`package.move_file` raise it. When you write a download yourself, as `storage.ftp` does, open its file with
`package.writes.opened(path, "ab")`, which guards the disk and lets the errors of the connection
through. Let `WriteFailed` pass: put `except WriteFailed: raise` before an
`except Exception`. The runner fails the run also when a strategy goes on, but an item that was
marked as failed meanwhile would be missing when the capture is resumed.

For a response 401, 403, 429 or 451 raise what `ctx.http.refusal(url, status)` returns: it
tells a block from a missing login and suggests a proxy where one can help. When the API
says in its answer which right is missing, raise `AccessDenied` with its words instead.

## Resumable strategies

A strategy with the `resumable` capability must continue an interrupted capture:

1. Keep state in `package.tmp`, typically a SQLite file: `web.site.http` uses
   `frontier.sqlite`, `storage.ftp` `ftp.sqlite`, `import.mail` `mail.sqlite`.
2. When `ctx.resume` is true, load the state and skip what is done. The run may have been
   killed between any two steps, so write what belongs to one item, such as its entity and the
   mark that it is done, in one transaction: otherwise a resumed capture has the item twice.
3. Never append to an old WARC file. `ctx.start_warc` repairs the last file and opens a new
   one with the next serial number.

The runner resumes only when the strategy id and the options are the same as in the
interrupted run. Once `run` has returned and the entities are written, the runner does not call
it again for this capture: a run killed after that point is only finalized.

## Safety rules

Strategies enforce safety in code (FR-AGT-07); see
[safety and ethics](../concepts/safety-and-ethics.md):

- respect `network.per_host_rps`, `per_host_connections` and `robots_policy` where they
  apply, and set `RunOutput.robots_policy`; pace requests with `ctx.pace`, not with a
  counter of your own, so captures that run at the same time share the rate;
- do not bypass logins, paywalls, CAPTCHA or bot checks: stop with `AccessDenied` or
  `Blocked`;
- use only credentials from `ctx.credentials`, of the kinds declared in `permissions`;
- keep secrets out of WARC, entities, logs and messages: use `mask_url` for URLs you put
  anywhere.

## A detector

If no existing detector recognizes your resource, add one. A detector satisfies the
`Detector` protocol:

```python
from typing import ClassVar

from maruvan_core.detect import ProbeContext, make_candidate
from maruvan_core.plugin_api import ResourceCandidate


class FileDetector:
    id: ClassVar[str] = "file"
    priority: ClassVar[int] = 90      # higher runs first
    generic: ClassVar[bool] = False   # True only for fallbacks such as plain websites

    def match_url(self, url: str) -> float:
        """No network: 0 means not mine, 1.0 means the URL surely belongs to my platform."""
        ...

    async def probe(self, url: str, ctx: ProbeContext) -> list[ResourceCandidate]:
        response = await ctx.try_get(url, max_bytes=64 * 1024)
        if response is None or response.status >= 400:
            return []
        ...
        return [make_candidate("file", "file", response.url, confidence=0.95, title=name)]
```

- `match_url` must be cheap and offline. A score of `1.0` with candidates found makes the
  detection exclusive: generic page and site candidates are not added.
- `probe` must use `ctx` (`get`, `try_get`, `head`) and never its own HTTP client. The
  context enforces the shared budget of 20 requests and 15 seconds and caches responses.
- A probe that fails returns nothing; it must not break detection.

The real detectors are in `maruvan_strategies/detectors.py` and the subpackages
(`wiki/detectors.py`, `ftp/detectors.py`, `s3/detectors.py`, `nextcloud/detectors.py`).

## External tools

A strategy may run a proven tool as a separate program instead of reimplementing it
([ADR-0009](../adr/0009-external-tools.md), in Russian). Copyleft tools are always run this
way ([ADR-0001](../adr/0001-license.md)). The adapter is `maruvan_core.tools`:

1. Describe the tool with a `ToolSpec`: name, supported versions (`">=1.0.8,<2"`), how to
   read its version, license, homepage, an install hint and a map of its exit codes.
   Register it in the `maruvan.tools` entry point group; the built-in specs are in
   `maruvan_strategies/external_tools.py`. A Python tool that imports a package without
   declaring it gets the name of the package in `also_install`: `maruvan tools install` puts
   it into the environment of the tool.
2. Name it in the strategy: `requires = ("tool:wparc",)` for a tool the strategy cannot
   work without, or `optional_requires = ("tool:readpst",)` for one it uses when present.
3. At run time, `find_tool(spec)` looks in the managed tools folder, then on `PATH`, and
   checks the version; `status.tool()` gives a `Tool`. `Tool.run` (async) or `run_sync`
   runs it without a shell, writes its output to `data/logs/<tool>.log` with secrets
   masked, maps exit codes to errors, stops it on cancel and adds it to `software` in the
   manifest. `Tool.raw_dir(ctx)` is `data/raw/<tool>/` for the tool's native output.

A tool may also come as a container image (since 0.7, [ADR-0068](../adr/0068-browsertrix.md)): give the `ToolSpec` an
`image` (`ContainerImage`, a repository and the digest of its index) and `pinned`, its version. `find_tool` then looks for Docker or
Podman and the image, and `Tool.run_container` starts it with the folders that you name and nothing else of the
computer. Declare the capability `needs_docker`. The real example is `maruvan_strategies/browsertrix/`; its tests use the
fake engine of `tests/container_fixture.py`.

Maruvan never installs a tool. A missing required tool makes the strategy unavailable in
`describe` and `maruvan run` exits with code 4 and the install hint. The real example is
`maruvan_strategies/mail/readpst.py`. Tests use the fake tool of `tests/tool_fixture.py`,
never a real one.

## Registering

Add entry points to the `pyproject.toml` of the distribution. The built-ins are registered
in `packages/maruvan-strategies/pyproject.toml`:

```toml
[project.entry-points."maruvan.strategies"]
"file.http" = "maruvan_strategies.file_http:FileHttp"

[project.entry-points."maruvan.detectors"]
file = "maruvan_strategies.detectors:FileDetector"

[project.entry-points."maruvan.normalizers"]
web_site = "maruvan_strategies.web_site_normalize:WebSiteNormalizer"
```

After `uv sync` (or `pip install` of a third-party plugin) the strategy appears in:

```bash
uv run maruvan describe --json
```

The registry skips a class that fails to load or lacks a required attribute, with a
warning. If two distributions register the same strategy id, the first one wins.

## Testing

Test the strategy end to end against a local server; never against real sites. A typical
test writes a project file, calls `run_project` and checks the package:

```python
from http_server import serve
from maruvan_core.events import Emitter
from maruvan_core.runner import RunRequest, run_project


def test_download_creates_valid_package(tmp_path):
    with serve() as base_url:
        # write_project is a helper of the test module: it writes a project.yaml
        project = write_project(tmp_path, f"{base_url}/file.bin")
        result = run_project(
            RunRequest(path=project, storage_root=tmp_path / "storage",
                       events=Emitter(), http_backoff=0.0)
        )
    assert result.exit_code == 0
    # validate the bag, the manifest schema, WARC records, entities…
```

`tests/test_run_file_http.py` is a complete example.

Check at least: the exit code, a valid BagIt bag (`bagit`), `maruvan.json` against the
`manifest` schema, entities against the `entity` schema, the WARC records, masking of
secrets, and resume after an interruption for a `resumable` strategy. The fixture in
`tests/conftest.py` also checks each finished capture against `produces` of its strategy, and
that its normalizer, if it has one, makes the same entities again. See
[testing](testing.md) for the local servers and rules.

## Documentation

When the strategy works:

1. Describe `extra` in the strategy's schema in `maruvan-schemas` and its raw formats in
   [the capture package](../concepts/capture-package.md#schemas-of-the-data).
2. Regenerate the strategy reference from the code:

   ```bash
   uv run python scripts/gen_strategy_reference.py
   ```

3. Add or extend a page in [guides](../guides/README.md).
4. Add the strategy to the list of sources in the README and update the
   [roadmap](../roadmap.md).
5. If the strategy is in the catalog, keep its section in
   [`03-strategies.md`](../03-strategies.md) in line with what was built.

The full checklist: [documentation](documentation.md#when-you-change-the-code).
