---
paths:
  - "packages/maruvan-core/src/maruvan_core/credentials.py"
  - "packages/maruvan-core/src/maruvan_core/secretstore.py"
  - "packages/maruvan-core/src/maruvan_core/cookies.py"
  - "packages/maruvan-core/src/maruvan_core/hosts.py"
  - "tests/keyring_fixture.py"
  - "tests/tls_server.py"
  - "tests/test_credential*.py"
  - "tests/test_os_keyring.py"
  - "tests/test_cookies_login.py"
  - "tests/test_client_cert.py"
  - "tests/test_browser_profile.py"
---

# Credentials

## References and browser profiles

Credentials (`credentials.py`, ADR-0018): projects list references `kind:name` in `credentials`;
`ctx.credentials` resolves only listed ones, and a listed one makes the capture mask cookies
(ADR-0016). Browser profiles (`browser_profile:NAME`) are 0700 folders under the user data dir
(`MARUVAN_CREDENTIALS_DIR` in tests), created by `maruvan auth login browser`; session cookies are
kept in the profile between browser runs.

## Client certificates

Client certificates (`client_cert:NAME`, ADR-0021) are PEM files in the same kind of folder, mounted
by `HttpSession` only for the hosts they are bound to; tests make them with `trustme`.

## Application passwords and API keys

Application passwords (`app_password:NAME`, `LOGIN:PASSWORD`) and API keys (`api_key:NAME`) come
from `MARUVAN_CRED_<NAME>`, the file named by `MARUVAN_CRED_<NAME>_FILE` or the OS keyring, in this
order, given by the user, never by an agent or a project; `key=` is masked in WARC (FR-REC-02).
`secretstore.py` (FR-AUTH-02, ADR-0034) is the only user of the `keyring` library:
`maruvan auth add` saves the secret there (the passphrase of a certificate key too), the credential
folder keeps a reference in `secret`; a backend below priority 1 counts as none, and a saved secret
does not follow to a new site without a person at the terminal. Tests have no keyring; the fixture
`os_keyring` (`tests/keyring_fixture.py`) gives one made of a file.

Both go only to the hosts the user bound them to with `maruvan auth add KIND --host`
(`CredentialStore.bind_secret`, FR-AUTH-11, ADR-0033): `Credentials.app_password(ref, host)` and
`api_key(ref, host)` refuse any other host (exit 4) and an unverified TLS; `strategies` in the
metadata keeps a credential of any kind to some strategies. A project file cannot read
`${MARUVAN_CRED_…}`. Tests bind a secret first, with `MARUVAN_CREDENTIALS_DIR` set.

## Cookies of a login

Cookies of a login (`cookies:NAME`, FR-AUTH-12, ADR-0035):
`maruvan auth add cookies --file cookies.txt --host HOST` copies those of the named sites into a
0700 folder. `cookies.py` has the parser and `LoginCookieJar`, the jar of every `HttpSession`: a
login has a jar of its own that only its sites get and fill, never saved with a capture. Requests
are built with `HttpSession._build_request`, never with the httpx client directly. `web.site.http`
and `web.site.browser` skip links that log out (`ends_session`, reason `logout`) when
`http.has_login(url)`; a strategy declares `credentials:cookies` only if all its requests go through
`ctx.http`. The one exception is `video.ytdlp`, which gives yt-dlp a temporary file with the cookies cut down to the named hosts
(`cookie_lines` in `video/ytdlp.py`, ADR-0062). Host rules are in `hosts.py`. Tests in `tests/test_cookies_login.py`.
