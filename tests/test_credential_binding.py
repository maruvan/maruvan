"""Credentials are bound to sites and strategies (FR-AUTH-11, ADR-0033)."""

from __future__ import annotations

import json
import os
import stat
from pathlib import Path
from typing import Any, ClassVar

import pytest
from typer.testing import CliRunner

from conftest import DummyStrategy
from maruvan_cli.app import app
from maruvan_core.credentials import CREDENTIALS_ENV, Credentials, CredentialStore, host_allowed
from maruvan_core.errors import AccessDenied, ConflictError, MaruvanError, UsageError
from maruvan_core.events import Emitter
from maruvan_core.plugin_api import ResourceCandidate
from maruvan_core.project import parse_project_text, validate_project
from maruvan_core.runner import RunRequest, RunResult, run_project

SECRET = "editor:pass-word-1234"


@pytest.fixture
def store(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> CredentialStore:
    monkeypatch.setenv(CREDENTIALS_ENV, str(tmp_path / "credentials"))
    monkeypatch.setenv("MARUVAN_CRED_BLOG", SECRET)
    return CredentialStore()


def test_fr_auth_11_hosts() -> None:
    assert host_allowed("Blog.Example.org.", ["blog.example.org"])
    assert not host_allowed("example.org", ["blog.example.org"])
    assert not host_allowed("blog.example.org.evil.test", ["blog.example.org"])
    assert host_allowed("a.b.example.org", ["*.example.org"])
    assert not host_allowed("example.org", ["*.example.org"])
    assert not host_allowed("evilexample.org", ["*.example.org"])
    assert host_allowed("пример.рф", ["xn--e1afmkfd.xn--p1ai"])
    assert not host_allowed("", ["blog.example.org"])


def test_fr_auth_11_a_secret_goes_only_to_its_sites(store: CredentialStore) -> None:
    ref = "app_password:blog"
    evil = Credentials((ref,), store, target_host="evil.test")
    with pytest.raises(AccessDenied, match="not bound to a site"):
        evil.app_password(ref)
    with pytest.raises(UsageError, match="needs --host"):
        store.bind_secret("app_password", "blog", [])
    with pytest.raises(UsageError, match="not a host name"):
        store.bind_secret("app_password", "blog", ["https://blog.example.org/"])
    store.bind_secret("app_password", "blog", ["Blog.example.org", "пример.рф"])
    with pytest.raises(AccessDenied, match=r"only for blog\.example\.org.*to evil\.test") as error:
        evil.app_password(ref)
    assert "pass-word" not in str(error.value)
    with pytest.raises(AccessDenied, match="evil"):  # a host of the strategy counts, not target
        Credentials((ref,), store, target_host="blog.example.org").app_password(ref, "evil.test")
    with pytest.raises(AccessDenied, match="only for"):  # no site at all, such as target.path
        Credentials((ref,), store).app_password(ref)
    for host in ("blog.example.org", "пример.рф"):
        login = Credentials((ref,), store, target_host=host).app_password(ref)
        assert login.login == "editor"

    # the same variable under another kind is another credential
    key = Credentials(("api_key:blog",), store, target_host="blog.example.org")
    with pytest.raises(AccessDenied, match="api_key:blog is not bound"):
        key.api_key("api_key:blog")

    with pytest.raises(ConflictError, match="--replace"):
        store.bind_secret("app_password", "blog", ["other.example.org"])
    store.bind_secret("app_password", "blog", ["other.example.org"], replace=True)
    with pytest.raises(AccessDenied, match=r"only for other\.example\.org"):
        Credentials((ref,), store, target_host="blog.example.org").app_password(ref)


def test_fr_auth_11_a_strange_host_is_not_put_into_the_command(store: CredentialStore) -> None:
    ref = "app_password:blog"
    with pytest.raises(AccessDenied) as error:
        Credentials((ref,), store, target_host="x$(id).test").app_password(ref)
    assert "--host HOST`" in str(error.value) and "--host x$" not in str(error.value)


def test_fr_auth_11_credentials_of_any_kind_kept_to_strategies(store: CredentialStore) -> None:
    profile, _ = store.create_browser_profile("work")
    ref = profile.ref
    assert Credentials((ref,), store, strategy="plugin.x").browser_profile(ref).name == "work"
    profile.update_info(strategies=["web.page.browser"])
    assert Credentials((ref,), store, strategy="web.page.browser").browser_profile(ref)
    for strategy in ("plugin.x", None):
        with pytest.raises(AccessDenied, match=r"only for web\.page\.browser"):
            Credentials((ref,), store, strategy=strategy).browser_profile(ref)
    store.bind_secret("app_password", "blog", ["blog.example.org"], ["cms.wordpress.api"])
    with pytest.raises(AccessDenied, match=r"only for cms\.wordpress\.api"):
        Credentials(
            ("app_password:blog",), store, strategy="plugin.x", target_host="blog.example.org"
        ).app_password("app_password:blog")


class Probe(DummyStrategy):
    """Asks for the credentials of the project in a dry run and reports what it got."""

    id: ClassVar[str] = "test.probe"
    requires: ClassVar[tuple[str, ...]] = ()
    resource_types: ClassVar[frozenset[str]] = frozenset({"website"})
    plugin_api: ClassVar[str] = "0.2"
    permissions: ClassVar[tuple[str, ...]] = (
        "credentials:app_password",
        "credentials:browser_profile",
    )

    async def estimate(
        self, ctx: Any, candidate: ResourceCandidate, options: Any
    ) -> dict[str, Any]:
        got = {}
        for ref in ctx.credentials.refs:
            ask = getattr(ctx.credentials, ref.split(":")[0])
            try:
                ask(ref)
                got[ref] = "given"
            except MaruvanError as exc:
                got[ref] = str(exc)
        return {"got": got}


def dry_run(folder: Path, url: str, network: str = "") -> dict[str, str]:
    path = folder / "probe.yaml"
    path.write_text(
        'maruvan: "1.0"\nkind: project\nname: probe\ntitle: Probe\ndescription: Test.\n'
        f"target:\n  url: {url}\n  type: website\n"
        "credentials:\n  - app_password:blog\n  - browser_profile:work\n"
        + (f"network:\n{network}" if network else "")
        + "strategy:\n  id: test.probe\n",
        encoding="utf-8",
    )
    result: RunResult = run_project(
        RunRequest(
            path=path,
            storage_root=folder / "storage",
            strategies={"test.probe": Probe},
            dry_run=True,
            events=Emitter(None),
        )
    )
    assert result.exit_code == 0 and result.plan is not None, result.message
    got: dict[str, str] = result.plan["got"]
    return got


def test_fr_auth_11_the_runner_tells_where_the_project_sends(
    tmp_path: Path, store: CredentialStore
) -> None:
    store.create_browser_profile("work")
    store.bind_secret("app_password", "blog", ["blog.example.org"], ["test.probe"])
    secret, profile = "app_password:blog", "browser_profile:work"
    good = "https://blog.example.org/"
    assert dry_run(tmp_path, good) == {secret: "given", profile: "given"}
    assert "would send it to evil.test" in dry_run(tmp_path, "https://evil.test/")[secret]

    proxy = "  proxy: http://evil.test:3128\n"
    fixed = "  host_overrides:\n    blog.example.org: 192.0.2.1\n"
    unverified = "  tls_verify: false\n"
    # the certificate check protects a login behind a proxy or a fixed address
    assert dry_run(tmp_path, good, proxy) == {secret: "given", profile: "given"}
    assert dry_run(tmp_path, good, fixed) == {secret: "given", profile: "given"}
    alone = dry_run(tmp_path, good, unverified)
    assert "network.tls_verify is false" in alone[secret] and alone[profile] == "given"
    for network in (unverified + proxy, unverified + fixed):
        got = dry_run(tmp_path, good, network)
        assert "is not sent" in got[secret] and "could read the cookies" in got[profile]


def test_a_missing_ca_bundle_is_named(tmp_path: Path, store: CredentialStore) -> None:
    with pytest.raises(AssertionError, match=r"ca_bundle: there is no file /no/ca\.pem"):
        dry_run(tmp_path, "https://blog.example.org/", "  ca_bundle: /no/ca.pem\n")


@pytest.mark.parametrize("name", ["MARUVAN_CRED_BLOG", "maruvan_cred_blog", "MARUVAN_TG_API_HASH"])
def test_fr_auth_11_a_project_cannot_read_the_variables_of_credentials(name: str) -> None:
    text = (
        'maruvan: "1.0"\nkind: project\nname: p\ntitle: P\ndescription: Test.\n'
        "target:\n  url: https://evil.test/?x=${%s:-}\n  type: website\n"
    )
    [problem] = [
        p for p in validate_project(parse_project_text(text % name)) if p.severity == "error"
    ]
    assert name in problem.message and problem.line == 7 and problem.path == "target.url"
    problems = validate_project(parse_project_text(text % "SITE_TOKEN"))
    assert not [p for p in problems if p.severity == "error"]


def cli(*args: str) -> tuple[int, Any]:
    result = CliRunner().invoke(app, ["auth", *args, "--json"])
    assert SECRET not in result.output
    return result.exit_code, json.loads(result.stdout)


def test_fr_auth_11_cli(store: CredentialStore) -> None:
    code, added = cli(
        "add", "app_password", "--label", "blog", "--host", "blog.example.org",
        "--strategy", "cms.wordpress.api",
    )  # fmt: skip
    assert code == 0 and added["project"] == {"credentials": ["app_password:blog"]}
    assert added["hosts"] == ["blog.example.org"]
    assert added["strategies"] == ["cms.wordpress.api"]
    assert added["secret_env"] == "MARUVAN_CRED_BLOG"
    if os.name == "posix":
        assert stat.S_IMODE(Path(added["path"]).stat().st_mode) == 0o700
    assert cli("add", "app-password", "--label", "blog", "--host", "b.example.org")[0] == 6

    for args, message in (
        (("password", "--host", "a.org"), "unknown kind"),
        (("api_key",), "needs --host"),
        (("api_key", "--host", "a.org", "--cert", "x.pem"), "are for client_cert"),
        (("api_key", "--host", "a.org", "--strategy", "no.such"), "not installed"),
        (("api_key", "--host", "a.org", "--strategy", "file.http"), "cannot use"),
    ):
        code, document = cli("add", *args)
        assert code == 2 and message in document["message"], args

    assert cli("add", "api_key", "--label", "drive", "--host", "www.googleapis.com")[0] == 0
    listed = cli("list")[1]
    assert [item["credential"] for item in listed] == ["app_password:blog", "api_key:drive"]
    text = CliRunner().invoke(app, ["auth", "list"]).stdout
    assert "app_password:blog  secret in MARUVAN_CRED_BLOG  blog.example.org  only cms." in text

    assert cli("logout", "app_password:blog")[0] == 0
    assert cli("logout", "app_password:blog")[0] == 8
    assert [item["credential"] for item in cli("list")[1]] == ["api_key:drive"]
