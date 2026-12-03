"""Strategy telegram.channel.mtproto and the Telegram login on a fake client (catalog 1.6, AC-08).

No test talks to Telegram or imports Telethon objects here: ``telegram_fake`` implements
``TelegramClientPort``. The Telethon adapter is tested offline in test_telegram_telethon.py.
"""

from __future__ import annotations

import gzip
import json
import os
import stat
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from jsonschema import Draft202012Validator
from typer.testing import CliRunner

import maruvan_schemas
import telegram_fake as fake
from maruvan_cli import app as cli
from maruvan_core.credentials import CREDENTIALS_ENV, CredentialStore
from maruvan_core.events import Emitter
from maruvan_core.exitcodes import ExitCode
from maruvan_core.runner import RunRequest, RunResult, run_project
from maruvan_strategies.telegram import client as port
from maruvan_strategies.telegram import mtproto
from maruvan_strategies.telegram.client import TextEntity, chat_ref
from maruvan_strategies.telegram.richtext import to_html

runner = CliRunner()


@pytest.fixture
def credentials(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> CredentialStore:
    root = tmp_path / "credentials"
    monkeypatch.setenv(CREDENTIALS_ENV, str(root))
    return CredentialStore(root)


@pytest.fixture
def world(monkeypatch: pytest.MonkeyPatch) -> fake.World:
    world = fake.World()
    fake.install(monkeypatch, world)
    return world


@pytest.fixture
def sleeps(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    """Waits of the strategy, recorded instead of slept."""
    recorded: list[float] = []

    async def no_sleep(seconds: float) -> None:
        recorded.append(seconds)

    monkeypatch.setattr(mtproto, "_sleep", no_sleep)
    return recorded


def project(tmp_path: Path, url: str = f"https://t.me/{fake.CHANNEL}", options: str = "") -> Path:
    path = tmp_path / "channel.yaml"
    path.write_text(
        'maruvan: "1.0"\nkind: project\nname: tg-account\ntitle: Telegram Account Test\n'
        f"description: Telegram test.\ntarget:\n  url: {url}\n  type: telegram.channel\n"
        "credentials: [telegram:main]\n"
        "strategy:\n  id: telegram.channel.mtproto\n  options:\n    batch_delay: 0\n" + options,
        encoding="utf-8",
    )
    return path


class Events:
    def __init__(self) -> None:
        self.items: list[dict[str, Any]] = []

    def __call__(self, event: dict[str, Any]) -> None:
        self.items.append(event)

    def of(self, kind: str) -> list[dict[str, Any]]:
        return [e for e in self.items if e["event"] == kind]


def run(path: Path, tmp_path: Path, events: Events | None = None, **kw: Any) -> RunResult:
    return run_project(
        RunRequest(
            path=path,
            storage_root=tmp_path / "storage",
            events=Emitter(events) if events is not None else Emitter(),
            **kw,
        )
    )


def lines(capture: Path, name: str) -> list[dict[str, Any]]:
    text = (capture / f"data/raw/telegram/{name}").read_text(encoding="utf-8")
    return [json.loads(line) for line in text.splitlines()]


def entities(capture: Path) -> list[dict[str, Any]]:
    with gzip.open(capture / "data/normalized/entities.jsonl.gz", "rt", encoding="utf-8") as fh:
        return [json.loads(line) for line in fh]


def all_text(folder: Path) -> Iterator[tuple[Path, str]]:
    for path in folder.rglob("*"):
        if path.is_file():
            data = path.read_bytes()
            if path.suffix == ".gz":
                data = gzip.decompress(data)
            yield path, data.decode("utf-8", errors="replace")


def answer(stdout: str) -> Any:
    """The JSON document of a command that prompted: Click's test runner echoes typed
    input to stdout, a terminal does not."""
    return json.loads(stdout[stdout.index("{") :])


# --- links and text ----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("value", "kind", "target", "message"),
    [
        ("@archivetest", "username", "archivetest", None),
        ("https://t.me/archivetest", "username", "archivetest", None),
        ("https://t.me/s/archivetest", "username", "archivetest", None),
        ("https://telegram.me/archivetest/42", "username", "archivetest", 42),
        ("https://t.me/c/1234567/89", "internal", "1234567", 89),
        ("https://t.me/+AbCdEf123456", "invite", "AbCdEf123456", None),
        ("https://t.me/joinchat/AbCdEf123456", "invite", "AbCdEf123456", None),
        ("tg://resolve?domain=archivetest", "username", "archivetest", None),
    ],
)
def test_chat_links(value: str, kind: str, target: str, message: int | None) -> None:
    ref = chat_ref(value)
    assert ref is not None and (ref.kind, ref.value, ref.message_id) == (kind, target, message)
    if kind == "invite":
        assert target not in str(ref)  # an invite hash opens the chat: never shown


@pytest.mark.parametrize("value", ["https://example.org/x", "https://t.me/s", "@ab", "t.me"])
def test_not_chat_links(value: str) -> None:
    assert chat_ref(value) is None


def test_fr_ent_04_rich_text_is_sanitized_html() -> None:
    text = "Привет 😀 жирный курсив\nстрока <script>"
    html = to_html(
        text,
        [
            TextEntity("bold", 10, 13),  # UTF-16: the emoji takes two units
            TextEntity("italic", 17, 6),
            TextEntity("text_url", 0, 6, url="javascript:alert(1)"),
            TextEntity("mention_name", 0, 6),
        ],
    )
    assert html == ("<a>Привет</a> 😀 <b>жирный <i>курсив</i></b><br>строка &lt;script&gt;")
    overlapping = to_html("abcdef", [TextEntity("bold", 0, 4), TextEntity("italic", 2, 4)])
    assert overlapping == "<b>ab<i>cd</i></b><i>ef</i>"
    mention = to_html("@durov", [TextEntity("mention", 0, 6)])
    assert mention == '<a href="https://t.me/durov" rel="nofollow noopener">@durov</a>'


# --- login (FR-AUTH-06, AC-08) -----------------------------------------------------------


def test_ac_08_login_in_the_terminal_then_logout(
    credentials: CredentialStore, world: fake.World, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(cli, "_interactive", lambda: True)
    typed = f"{fake.API_ID}\n{fake.API_HASH}\n{fake.PHONE}\n{fake.CODE}\n{fake.PASSWORD}\n"
    result = runner.invoke(cli.app, ["auth", "login", "telegram", "--label", "main"], input=typed)
    assert result.exit_code == 0, result.output
    assert result.stdout.strip().endswith("saved: telegram:main")
    assert "Maruvan uses the Telegram API" in result.stderr
    assert "separate account" in result.stderr and "Never send the code" in result.stderr
    session = credentials.telegram_session("main")
    assert session.exists() and session.client_file(fake.MARKER).exists()
    assert session.api() == (fake.API_ID, fake.API_HASH)
    if os.name == "posix":
        assert stat.S_IMODE(session.path.stat().st_mode) == 0o700
        for item in session.path.iterdir():
            assert stat.S_IMODE(item.stat().st_mode) == 0o600, item
    for path, text in all_text(credentials.root):
        # NFR-PRIV-04: neither the phone nor the code nor the password is kept
        for value in (fake.PHONE, fake.CODE, fake.PASSWORD):
            assert value not in text, (path, value)

    listed = runner.invoke(cli.app, ["auth", "list", "--json"])
    [item] = json.loads(listed.stdout)
    assert item["credential"] == "telegram:main" and item["client"] == "fake-telegram"
    assert fake.API_HASH not in listed.stdout and fake.PHONE not in listed.stdout

    again = runner.invoke(cli.app, ["auth", "login", "telegram", "--json"], input=typed)
    assert again.exit_code == ExitCode.CONFLICT

    out = runner.invoke(cli.app, ["auth", "logout", "telegram:main", "--json"])
    assert out.exit_code == 0, out.output
    assert json.loads(out.stdout) == {"credential": "telegram:main", "removed": True, "ended": True}
    assert world.logged_out == ["main"]  # the session is ended on Telegram's side
    assert not session.path.exists()


def test_login_keys_from_the_environment_and_json(
    credentials: CredentialStore, world: fake.World, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(cli, "_interactive", lambda: True)
    monkeypatch.setenv("MARUVAN_TG_API_ID", str(fake.API_ID))
    monkeypatch.setenv("MARUVAN_TG_API_HASH", fake.API_HASH)
    typed = f"{fake.PHONE}\n{fake.CODE}\n{fake.PASSWORD}\n"
    result = runner.invoke(
        cli.app, ["auth", "login", "telegram", "--label", "work", "--json"], input=typed
    )
    assert result.exit_code == 0, result.output
    document = answer(result.stdout)
    assert document["credential"] == "telegram:work"
    assert document["project"] == {
        "credentials": ["telegram:work"],
        "strategy_options": {"credential": "telegram:work"},
    }


def test_login_needs_a_person_at_a_terminal(
    credentials: CredentialStore, world: fake.World, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(cli, "_interactive", lambda: False)
    result = runner.invoke(cli.app, ["auth", "login", "telegram", "--json"], input="x\n")
    assert result.exit_code == ExitCode.USAGE
    assert "your own terminal" in json.loads(result.stdout)["message"]
    assert not (credentials.root / "telegram").exists()


def test_wrong_code_saves_nothing(
    credentials: CredentialStore, world: fake.World, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(cli, "_interactive", lambda: True)
    typed = f"{fake.API_ID}\n{fake.API_HASH}\n{fake.PHONE}\n00000\n"
    result = runner.invoke(cli.app, ["auth", "login", "telegram", "--json"], input=typed)
    assert result.exit_code == ExitCode.NEEDS_ACCESS
    assert "code" in answer(result.stdout)["message"]
    assert not credentials.telegram_session("main").path.exists()


def test_login_without_telethon_says_how_to_install(
    credentials: CredentialStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(cli, "_interactive", lambda: True)
    monkeypatch.setattr(port, "telethon_installed", lambda: False)
    result = runner.invoke(cli.app, ["auth", "login", "telegram", "--json"])
    assert result.exit_code == ExitCode.NEEDS_ACCESS
    assert "maruvan[telegram]" in json.loads(result.stdout)["message"]


def test_bad_api_hash_is_refused(
    credentials: CredentialStore, world: fake.World, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(cli, "_interactive", lambda: True)
    result = runner.invoke(
        cli.app, ["auth", "login", "telegram", "--json"], input=f"{fake.API_ID}\nnot-a-hash\n"
    )
    assert result.exit_code == ExitCode.USAGE
    assert not credentials.telegram_session("main").path.exists()


def test_logout_local_only_when_telegram_cannot_be_reached(
    credentials: CredentialStore, world: fake.World
) -> None:
    fake.logged_in(credentials)
    world.flood("logout", 100)
    failed = runner.invoke(cli.app, ["auth", "logout", "telegram:main", "--json"])
    assert failed.exit_code == ExitCode.BLOCKED
    assert "--local-only" in json.loads(failed.stdout)["message"]
    assert credentials.telegram_session("main").exists()
    done = runner.invoke(cli.app, ["auth", "logout", "telegram:main", "--local-only", "--json"])
    assert done.exit_code == 0 and json.loads(done.stdout)["ended"] is False
    assert not credentials.telegram_session("main").path.exists()


# --- capture -----------------------------------------------------------------------------


@pytest.fixture
def full(
    tmp_path: Path, credentials: CredentialStore, world: fake.World, sleeps: list[float]
) -> tuple[RunResult, Events, fake.World, list[float]]:
    fake.logged_in(credentials)
    world.flood("iter_messages", 5)
    world.flood("iter_replies", 3)
    events = Events()
    result = run(project(tmp_path, options="    comments: true\n"), tmp_path, events)
    return result, events, world, sleeps


def test_ac_08_channel_with_comments_and_floodwait(
    full: tuple[RunResult, Events, fake.World, list[float]],
) -> None:
    result, events, _, sleeps = full
    assert result.exit_code == 0, result.message
    capture = result.capture_dir
    assert capture is not None and result.manifest is not None
    # FloodWait: waited exactly as long as Telegram asked, reported, then went on
    assert sleeps == [5, 3]
    waits = events.of("wait")
    assert [w["seconds"] for w in waits] == [5, 3]
    assert "FloodWait" in waits[0]["message"]
    states = [e["state"] for e in events.of("state")]
    assert states.count("waiting") == 2 and states[-1] == "running"
    stats = result.manifest["stats"]
    assert stats["flood_waits"] == 2 and stats["flood_wait_seconds"] == 8
    # FR-STR-12: the account risk and the terms are said before the work
    assert any("banned" in w["message"] for w in events.of("warning"))

    messages = lines(capture, "messages.jsonl")
    assert [m["id"] for m in messages] == fake.IDS
    assert messages[1]["message"]["_"] == "Message"  # the client object, kept as given
    comments = lines(capture, "comments.jsonl")
    assert [(c["post_id"], c["id"]) for c in comments] == [(40, 501), (40, 502), (40, 503)]
    accounts = lines(capture, "accounts.jsonl")
    assert {a["name"] for a in accounts} == {"Alice Example", "Bob Example"}
    channel = json.loads((capture / "data/raw/telegram/channel.json").read_text("utf-8"))
    assert channel["title"] == "Archive Test" and channel["participants"] == 1234
    assert channel["photo"] == "data/media/_channel/photo.jpg"

    photo = capture / "data/media/3/1-photo.jpg"
    assert photo.read_bytes() == fake.payload(f"{fake.CHANNEL_ID}/3", 68)
    assert (capture / "data/media/25/1-document.pdf").stat().st_size == 2100
    assert (capture / "data/media/35/1-voice.ogg").exists()
    assert (capture / "data/media/comments/502/1-photo.jpg").exists()
    assert not (capture / "data/media/20").exists()  # 200 MB > max_media_bytes
    skipped = (capture / "data/logs/skipped.tsv").read_text(encoding="utf-8")
    assert "max_media_bytes" in skipped

    coverage = result.manifest["coverage"]
    assert coverage["complete"] is True and coverage["messages"] == len(fake.IDS)
    assert coverage["newest_id"] == 45 and coverage["oldest_id"] == 1
    assert coverage["comments"] == {"threads": 1, "comments": 3, "failed_threads": 0}
    assert coverage["media"]["skipped"] == 1 and coverage["media"]["failed"] == 0
    assert "larger than max_media_bytes" in (result.message or "")


def test_provenance_without_phone_or_secrets(
    full: tuple[RunResult, Events, fake.World, list[float]],
) -> None:
    result, _, _, _ = full
    assert result.manifest is not None and result.capture_dir is not None
    manifest = result.manifest
    Draft202012Validator(maruvan_schemas.load("manifest")).validate(manifest)
    telegram = manifest["environment"]["telegram"]
    assert telegram == {
        "client": "fake-telegram",
        "client_version": "0.0.1",
        "api_layer": 999,
        "dc": 2,
        "account": "telegram:main",
    }
    assert {"name": "fake-telegram", "version": "0.0.1"} in manifest["software"]
    # ADR-0016: a listed credential masks cookies (there is no WARC, the rule still holds)
    assert "cookie" in manifest["environment"]["masked_headers"]
    assert not (result.capture_dir / "data/web").exists()  # MTProto is not HTTP: no WARC
    for path, text in all_text(result.capture_dir):
        for secret in (fake.PHONE, fake.API_HASH, "auth-key-of-the-fake", fake.PASSWORD):
            assert secret not in text, (path, secret)


def test_entities_match_the_schema_and_the_preview_shape(
    full: tuple[RunResult, Events, fake.World, list[float]],
) -> None:
    result, _, _, _ = full
    assert result.capture_dir is not None
    found = entities(result.capture_dir)
    validator = Draft202012Validator(maruvan_schemas.load("entity"))
    for entity in found:
        validator.validate(entity)
    kinds: dict[str, int] = {}
    for entity in found:
        kinds[entity["kind"]] = kinds.get(entity["kind"], 0) + 1
    assert kinds == {"channel": 1, "account": 2, "message": 42, "comment": 3, "media": 8}
    assert result.manifest is not None
    assert result.manifest["stats"]["entities"] == kinds
    by_native = {e["native_id"]: e for e in found}
    channel = by_native[fake.CHANNEL]
    assert channel["url"] == f"https://t.me/{fake.CHANNEL}"
    assert channel["extra"]["subscribers"] == 1234

    second = by_native[f"{fake.CHANNEL}/2"]
    assert second["url"] == f"https://t.me/{fake.CHANNEL}/2"
    assert second["content_html"].startswith(f"<a>{fake.SECRET_TEXT[:6]}</a>")
    assert "<i>курсив</i>" in second["content_html"]
    assert 'href="https://example.org/"' in second["content_html"]
    assert second["metrics"] == {
        "views": 102,
        "forwards": 2,
        "reactions": {"👍": 5, "custom:99": 1},
    }
    assert second["edited_at"] == "2026-03-01T10:20:00Z" and second["extra"]["edited"] is True
    assert second["raw_ref"] == {
        "capture_id": result.manifest["capture_id"],
        "artifact": "data/raw/telegram/messages.jsonl",
        "locator": "line:2",
    }

    photo_message = by_native[f"{fake.CHANNEL}/3"]
    [attachment] = photo_message["attachments"]
    media = next(e for e in found if e["id"] == attachment["entity_id"])
    assert media["file"]["path"] == "data/media/3/1-photo.jpg" and attachment["role"] == "photo"
    assert media["parent_id"] == photo_message["id"]

    reply = by_native[f"{fake.CHANNEL}/15"]
    assert reply["reply_to_id"] == by_native[f"{fake.CHANNEL}/12"]["id"]
    forwarded = by_native[f"{fake.CHANNEL}/12"]["extra"]["forwarded_from"]
    assert forwarded["name"] == "Other Channel" and forwarded["url"] == "https://t.me/otherchan/9"
    assert by_native[f"{fake.CHANNEL}/1"]["extra"]["service"] == "channel_create"
    assert by_native[f"{fake.CHANNEL}/4"]["author"]["name"] == "Редактор"
    assert by_native[f"{fake.CHANNEL}/20"]["extra"]["media"]["reason"] == "max_media_bytes"
    assert by_native[f"{fake.CHANNEL}/31"]["extra"]["link_preview"]["title"] == "Example"
    assert by_native[f"{fake.CHANNEL}/33"]["extra"]["poll"]["question"] == "Да?"

    post = by_native[f"{fake.CHANNEL}/40"]
    comment = by_native[f"{fake.CHANNEL}/40/comment/502"]
    assert comment["kind"] == "comment" and comment["thread_id"] == post["id"]
    assert comment["parent_id"] == post["id"]
    assert comment["url"] == f"https://t.me/{fake.CHANNEL}/40?comment=502"
    assert comment["reply_to_id"] == by_native[f"{fake.CHANNEL}/40/comment/501"]["id"]
    alice = by_native["user/501"]
    assert alice["kind"] == "account" and alice["url"] == "https://t.me/alice_example"
    assert by_native[f"{fake.CHANNEL}/40/comment/501"]["author"] == {
        "native_id": "user/501",
        "name": "Alice Example",
        "entity_id": alice["id"],
    }


def test_fr_exp_05_html_view_of_an_account_capture(
    full: tuple[RunResult, Events, fake.World, list[float]], tmp_path: Path
) -> None:
    result, _, _, _ = full
    out = tmp_path / "view"
    exported = runner.invoke(
        cli.app, ["export", str(result.capture_dir), "--format", "html", "-o", str(out), "--json"]
    )
    assert exported.exit_code == 0, exported.output
    document = json.loads(exported.stdout)
    assert any("credentials" in w for w in document["warnings"])  # FR-EXP-08
    messages = (out / "messages-1.html").read_text(encoding="utf-8")
    assert "<i>курсив</i>" in messages
    assert '<img src="data/media/3/1-photo.jpg"' in messages
    comments = (out / "comments-1.html").read_text(encoding="utf-8")
    assert "Ответ с фото" in comments


def test_limits_newest_first(
    tmp_path: Path, credentials: CredentialStore, world: fake.World, sleeps: list[float]
) -> None:
    fake.logged_in(credentials)
    result = run(project(tmp_path, options="    max_messages: 10\n    media_types: []\n"), tmp_path)
    assert result.exit_code == ExitCode.PARTIAL and result.capture_dir is not None
    assert [m["id"] for m in lines(result.capture_dir, "messages.jsonl")] == fake.IDS[-10:]
    assert result.manifest is not None
    assert result.manifest["coverage"]["stopped_by"] == "max_messages"
    assert not (result.capture_dir / "data/media/3").exists()
    assert "older messages are left" in (result.message or "")


def test_period_is_complete(
    tmp_path: Path, credentials: CredentialStore, world: fake.World, sleeps: list[float]
) -> None:
    fake.logged_in(credentials)
    options = "    date_from: 2026-03-02\n    date_to: 2026-03-03\n"
    result = run(project(tmp_path, options=options), tmp_path)
    assert result.exit_code == 0 and result.capture_dir is not None
    assert [m["id"] for m in lines(result.capture_dir, "messages.jsonl")] == [
        n for n in fake.IDS if 6 <= n <= 15
    ]


def test_batches_with_a_pause(
    tmp_path: Path,
    credentials: CredentialStore,
    world: fake.World,
    sleeps: list[float],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake.logged_in(credentials)
    monkeypatch.setattr(mtproto, "BATCH", 20)
    path = project(tmp_path, options="    media_types: []\n")
    path.write_text(path.read_text().replace("batch_delay: 0", "batch_delay: 1.5"))
    result = run(path, tmp_path)
    assert result.exit_code == 0
    assert world.calls.count("iter_messages") == 3  # 42 messages, 20 a batch
    assert sleeps == [1.5, 1.5]  # never two requests at once without the pause


def test_long_floodwait_pauses_and_the_same_command_continues(
    tmp_path: Path,
    credentials: CredentialStore,
    world: fake.World,
    sleeps: list[float],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake.logged_in(credentials)
    monkeypatch.setattr(mtproto, "BATCH", 20)
    world.flood("iter_messages", 0, 7200)  # the second batch: two hours
    events = Events()
    path = project(tmp_path, options="    max_flood_wait: 600\n    media_types: []\n")
    first = run(path, tmp_path, events)
    assert first.exit_code == ExitCode.BLOCKED
    assert "run the same command after" in (first.message or "")
    [blocked] = events.of("blocked")
    assert blocked["seconds"] == 7200
    [partial] = list((tmp_path / "storage").rglob("*.partial"))  # state is saved (exit code 7)
    assert (partial / ".tmp" / mtproto.STATE_FILE).exists()

    again = Events()
    second = run(path, tmp_path, again)
    assert second.exit_code == 0, second.message
    assert any("resuming" in (e.get("message") or "") for e in again.of("log"))
    assert second.capture_dir is not None
    assert [m["id"] for m in lines(second.capture_dir, "messages.jsonl")] == fake.IDS
    assert partial.name.removesuffix(".partial") == second.capture_dir.name


def test_fr_job_06_interrupted_download_resumes_from_the_offset(
    tmp_path: Path, credentials: CredentialStore, world: fake.World, sleeps: list[float]
) -> None:
    fake.logged_in(credentials)
    key = f"{fake.CHANNEL_ID}/25"
    world.fail_download[key] = 1000
    path = project(tmp_path, options="    media_concurrency: 1\n")
    with pytest.raises(RuntimeError):  # an unforeseen error keeps the partial capture
        run(path, tmp_path)
    second = run(path, tmp_path)
    assert second.exit_code == 0, second.message
    assert (key, 1000) in world.offsets  # continued where the file stopped
    assert second.capture_dir is not None
    document = second.capture_dir / "data/media/25/1-document.pdf"
    assert document.read_bytes() == fake.payload(key, 2100)


def test_incremental_saves_only_new_messages(
    tmp_path: Path, credentials: CredentialStore, world: fake.World, sleeps: list[float]
) -> None:
    fake.logged_in(credentials)
    path = project(tmp_path, options="    incremental: true\n    media_types: []\n")
    first = run(path, tmp_path)
    assert first.exit_code == 0 and first.manifest is not None
    assert first.manifest["parent_capture_id"] is None
    chat = world.chats[fake.CHANNEL_ID]
    for n in (46, 47):
        chat.messages[n] = fake.message(fake.CHANNEL_ID, n, f"Новое {n}")
    second = run(path, tmp_path)
    assert second.exit_code == 0 and second.manifest is not None
    assert second.capture_dir is not None
    assert [m["id"] for m in lines(second.capture_dir, "messages.jsonl")] == [46, 47]
    assert second.manifest["parent_capture_id"] == first.manifest["capture_id"]
    assert second.manifest["coverage"]["min_id"] == 45
    assert second.manifest["coverage"]["newest_id"] == 47


def test_group_messages_have_account_authors(
    tmp_path: Path, credentials: CredentialStore, world: fake.World, sleeps: list[float]
) -> None:
    fake.logged_in(credentials)
    result = run(project(tmp_path, url=f"https://t.me/{fake.GROUP}"), tmp_path)
    assert result.exit_code == 0 and result.capture_dir is not None
    found = {e["native_id"]: e for e in entities(result.capture_dir)}
    assert found[f"{fake.GROUP}/2"]["author"]["entity_id"] == found["user/502"]["id"]
    assert found[f"{fake.GROUP}/2"]["reply_to_id"] == found[f"{fake.GROUP}/1"]["id"]


def test_invite_link_needs_consent_to_join(
    tmp_path: Path, credentials: CredentialStore, world: fake.World, sleeps: list[float]
) -> None:
    fake.logged_in(credentials)
    url = f"https://t.me/+{fake.INVITE}"
    refused = run(project(tmp_path, url=url), tmp_path)
    assert refused.exit_code == ExitCode.NEEDS_ACCESS
    assert "join_invite" in (refused.message or "") and world.joined == []

    plan = run(project(tmp_path, url=url), tmp_path, dry_run=True)
    assert plan.exit_code == 0 and plan.plan is not None
    assert plan.plan["title"] == "Closed Channel" and world.joined == []
    assert any("join_invite" in w for w in plan.plan["warnings"])

    events = Events()
    joined = run(project(tmp_path, url=url, options="    join_invite: true\n"), tmp_path, events)
    assert joined.exit_code == 0, joined.message
    assert world.joined == [fake.CLOSED_ID]
    assert any("joining" in w["message"] for w in events.of("warning"))
    assert joined.capture_dir is not None
    found = {e["native_id"]: e for e in entities(joined.capture_dir)}
    assert found[f"c/{fake.CLOSED_ID}/5"]["url"] == f"https://t.me/c/{fake.CLOSED_ID}/5"
    for _, text in all_text(joined.capture_dir / "data"):
        assert fake.INVITE not in text  # the key to the chat stays in the project file


def test_dry_run_plan(
    tmp_path: Path, credentials: CredentialStore, world: fake.World, sleeps: list[float]
) -> None:
    fake.logged_in(credentials)
    result = run(project(tmp_path, options="    max_messages: 30\n"), tmp_path, dry_run=True)
    assert result.exit_code == 0 and result.plan is not None
    plan = result.plan
    assert plan["title"] == "Archive Test" and plan["members"] == 1234
    assert plan["estimate"]["messages"] == 30 and plan["comments_available"] is True
    assert any("banned" in w for w in plan["warnings"])
    assert not (tmp_path / "storage").exists()


def test_dry_run_without_login_or_library(
    tmp_path: Path, credentials: CredentialStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    result = run(project(tmp_path), tmp_path, dry_run=True)
    assert result.exit_code == 0 and result.plan is not None
    assert any("maruvan auth login telegram" in w for w in result.plan["warnings"])
    monkeypatch.setattr(port, "telethon_installed", lambda: False)
    result = run(project(tmp_path), tmp_path, dry_run=True)
    assert result.plan is not None
    assert any("maruvan[telegram]" in w for w in result.plan["warnings"])


def test_no_login_is_exit_4(
    tmp_path: Path, credentials: CredentialStore, world: fake.World
) -> None:
    result = run(project(tmp_path), tmp_path)
    assert result.exit_code == ExitCode.NEEDS_ACCESS
    assert "maruvan auth login telegram --label main" in (result.message or "")
    unlisted = project(tmp_path)
    unlisted.write_text(unlisted.read_text().replace("credentials: [telegram:main]\n", ""))
    result = run(unlisted, tmp_path)
    assert result.exit_code == ExitCode.NEEDS_ACCESS
    assert "credentials: [telegram:main]" in (result.message or "")


def test_revoked_session_is_exit_4(
    tmp_path: Path, credentials: CredentialStore, world: fake.World
) -> None:
    fake.logged_in(credentials)
    world.revoked.add("main")
    result = run(project(tmp_path), tmp_path)
    assert result.exit_code == ExitCode.NEEDS_ACCESS
    assert not list((tmp_path / "storage").rglob("*.partial"))


def test_failed_media_makes_the_capture_partial(
    tmp_path: Path, credentials: CredentialStore, world: fake.World, sleeps: list[float]
) -> None:
    fake.logged_in(credentials)
    world.unavailable.add(f"{fake.CHANNEL_ID}/10")
    result = run(project(tmp_path), tmp_path)
    assert result.exit_code == ExitCode.PARTIAL and result.manifest is not None
    assert result.manifest["coverage"]["media"]["failed"] == 1
    assert "failed to download" in (result.message or "")


def test_unknown_channel_is_exit_8(
    tmp_path: Path, credentials: CredentialStore, world: fake.World
) -> None:
    fake.logged_in(credentials)
    result = run(project(tmp_path, url="https://t.me/nosuchchannel"), tmp_path)
    assert result.exit_code == ExitCode.UNAVAILABLE


def test_session_is_locked_while_in_use(credentials: CredentialStore) -> None:
    from maruvan_core.errors import ConflictError

    session = fake.logged_in(credentials)
    with session.lock(), pytest.raises(ConflictError), session.lock():
        pass
