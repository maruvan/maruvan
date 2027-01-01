# Logins and client certificates

[Русская версия](../ru/guides/logins-and-certificates.md)

Most strategies save what anyone can see without a login. Six kinds of credentials let
Maruvan go further:

- a **browser profile** with your login to a site, for `web.page.browser` and `web.site.browser`
  ([ADR-0018](../adr/0018-browser-profiles.md));
- the **cookies of a login**, exported from your own browser, for `web.site.http`,
  `file.http`, `video.ytdlp` and the wikis ([ADR-0035](../adr/0035-cookies-import.md), in Russian);
- a **TLS client certificate** for sites that ask for one
  ([ADR-0021](../adr/0021-client-certificates.md));
- a **Telegram session** of your own account, for `telegram.channel.mtproto`
  ([ADR-0003](../adr/0003-telegram-client.md));
- a **WordPress application password** for `cms.wordpress.api` and `cms.wordpress.hybrid`;
- an **API key**, such as a Google API key for `cloud.gdrive.public`.

Profiles, cookies, certificates and Telegram sessions live on this computer, in folders that
only your OS user can open (mode 0700). Application passwords, API keys and the passphrases of
certificate keys are kept in [the keyring of your system](#the-keyring-of-your-system), or
come from an environment variable at run time. Project files refer to credentials by name, as
`kind:name`; secrets never go into project files, logs, WARC or packages.

## The rules

1. **No secrets in project files.** A project lists references such as
   `browser_profile:work` in `credentials`. A URL with a password in `target.url` or in an
   option is refused. Headers with secrets (`Authorization`, `Proxy-Authorization`,
   `X-Api-Key`, `Cookie`, `Set-Cookie`) are refused in `network.headers`. A token header
   of another name takes its value from the environment, see
   [Secret headers](#secret-headers).
2. **Environment variables are fine.** String fields accept `${VAR}` and
   `${VAR:-default}`. The copy of the project kept in each package has `${VAR}` as written,
   not the value.
3. **Only listed credentials are used.** A strategy gets only the references the project
   lists in `credentials`.
4. **Cookies are masked when credentials are used.** Under `network.mask_cookies: auto`
   (the default), a capture that lists credentials, sends a header of
   `network.mask_headers`, or uses a URL with a secret, masks the values of `Cookie` and
   `Set-Cookie` in WARC. `always` masks them in every capture. A
   capture without credentials keeps cookies as they are, so the archive replays like the
   original ([ADR-0016](../adr/0016-cookie-masking.md)).
5. **Use an account made for archiving.** A capture contains what the account sees,
   including personal data of other people. `maruvan export` warns when a capture was made
   with credentials.

## Browser profiles

A browser profile is a separate browser data folder where you log in to a site yourself.
Maruvan never sees the password. The profile keeps the login between runs, including
session cookies that a browser would drop on restart.

### Log in

Logging in needs the `browser` extra, an installed Chrome, Edge or Chromium and a desktop
session with a visible window. See [installation](../getting-started/installation.md).

```bash
maruvan auth login browser --label work --url https://example.org/login
```

A browser window opens with the profile `browser_profile:work`. Log in, then close the
window. The command waits until you close it, or until `--timeout` seconds pass (default
1800; `0` means no limit). `--browser` picks `auto`, `chrome`, `msedge` or `chromium`.

When it finishes, the command prints what to add to the project file.

### Use it in a project

```yaml
maruvan: "1.0"
kind: project
name: example-members-area
title: Example members area
description: Pages of the members area of example.org, recorded with a login.
target:
  url: https://example.org/members/
  type: web.page
  scope: page
credentials:
  - browser_profile:work
strategy:
  id: web.page.browser
  options:
    profile: browser_profile:work
```

The profile must be both listed in `credentials` and named in the `profile` option. A
profile that is named but not listed is refused, so cookies are always masked when a login
is used. Only one browser can use a profile at a time.

A capture with a profile acts as your account on the site. A site may limit or close an
account that automation uses, and its terms of use apply, so log in with a separate account
made for archiving. The dry-run plan and every run say so in a warning.

Browser profiles are for `web.page.browser` and, since 0.6, for `web.site.browser`, which crawls a
whole site with your login. A site that works without JavaScript is saved faster over HTTP with
[its cookies](#cookies-from-your-browser). The browser crawl does not follow links that log out.

## Cookies from your browser

A whole forum, a private wiki or a file for members needs a login too, and `web.site.http`,
`file.http`, [`video.ytdlp`](video.md#videos-that-need-a-login) and the wiki strategies do not open a browser. They can use the cookies of a login
you already have in your own browser (since 0.2, FR-AUTH-12).

1. Log in to the site in your browser, best with a separate account made for archiving that
   can only read.
2. Export the cookies of the site into a `cookies.txt` file in the Netscape format: the format
   of curl, wget and yt-dlp, which browser extensions such as "Get cookies.txt LOCALLY" write.
   An extension that reads cookies can read all your logins, so choose it with care.
3. Add the file once, in your own terminal, with the sites the cookies are for:

   ```bash
   maruvan auth add cookies --label forum --file cookies.txt --host forum.example.org
   ```

4. Delete `cookies.txt`: an export often has the logins of every site you use. Maruvan copies
   only the cookies of the `--host` sites and says how many it left out.
5. List the cookies in the project:

   ```yaml
   credentials:
     - cookies:forum
   strategy:
     id: web.site.http
   ```

What Maruvan does with them:

- **They go only to the sites you named**, even when the browser would send them to every
  subdomain of `example.org`. Name each site with its own `--host`, such as `example.org` and
  `www.example.org`; `*.example.org` means all subdomains. What these sites set during the
  capture goes back only to them too.
- **A project about another site** exits with code 4 and sends nothing. The cookies are also
  not sent when the project turns off the certificate check, or opens a site without HTTPS
  through its own `network.proxy` or `network.host_overrides`.
- **A crawl does not open links that log out**, such as `/logout` or `?action=logout`: the site
  would end the session, in your browser too. They are in `logs/skipped.tsv` with the reason
  `logout`. Other links that change something on the site are not recognised. An account that
  can only read is the safe choice; `exclude` keeps the crawl away from an address.
- **Cookies are masked in WARC** and never get into a package. The manifest names
  `cookies:forum` and its sites.
- **The end of a login.** A login ends when its cookies expire or when you log out in the
  browser. When all of them have expired, a run exits with code 4: export them again and add
  them with `--replace`. When the site ends the login earlier, Maruvan does not notice and
  saves what the site shows without it, so look at the first pages of the capture.
- **An interrupted capture** goes on only with the [same label](large-captures.md#stop-and-resume).

Detection works without the login: name the strategy in the project yourself when the site
shows nothing to strangers.

## Client certificates

Some portals ask the client for a TLS certificate. Add the certificate and its key once:

```bash
maruvan auth add client_cert --label portal --cert portal.pem --key portal-key.pem --host portal.example.org
```

- `--cert`: the PEM certificate, with the chain if needed.
- `--key`: the PEM private key, unless it is in the `--cert` file.
- `--host`: a site the certificate is for; repeat for several hosts. `*.example.org` covers
  the subdomains.
- `--replace`: replace an existing certificate with the same label.

The pair is checked and copied into the credentials folder. The certificate is sent only to
its hosts, even if another server asks for it.

For an encrypted key the command asks for its passphrase, checks the key and keeps the
passphrase in [the keyring of your system](#the-keyring-of-your-system) (since 0.2).
With `--no-keyring` it only checks the key, and you set
[a variable](#without-the-keyring) for each run.

List the certificate in the project:

```yaml
credentials:
  - client_cert:portal
```

The certificate is used by strategies that work over Maruvan's HTTP layer, such as
`web.site.http`, `file.http` and the wiki strategies. Browser strategies and `storage.ftp`
do not use it yet. The `warcinfo` record and the manifest name the reference and its hosts,
not the subject of the certificate.

When a site requires a certificate and gets none, the run says so and ends with exit code 4
(8 for `web.site.http`): the certificate is not added, is not for this host or is not listed in
the project. Some servers only close the connection, and then the message is about a network
error or a failed connection.

## Telegram sessions

`telegram.channel.mtproto` works through your own Telegram account. It needs the
[Telegram library](../getting-started/installation.md#optional-telegram-with-an-account).
Log in once, in your own terminal:

```bash
maruvan auth login telegram --label main
```

The command asks for the `api_id` and `api_hash` of your application from
[my.telegram.org](https://my.telegram.org) (or reads `MARUVAN_TG_API_ID` and
`MARUVAN_TG_API_HASH`), then your phone number, the login code and the two-step
verification password. The code and the password are typed without echo. It refuses to run
without a terminal and never takes these values as arguments or from files. **Never send
the code to anyone, an AI assistant included:** whoever has it has your account.

Before you log in, know that Telegram can limit or ban accounts that read a lot; an
account made for archiving is safer. Maruvan uses the Telegram API, and its terms apply.

The session folder keeps the client session and your API keys; the phone number is not
kept. One run at a time can use a session. List it in the project:

```yaml
credentials:
  - telegram:main
```

When the project lists several Telegram sessions, the strategy option `credential` picks
one. A session ended in the Telegram app makes the run exit with code 4: log in again.
See [Telegram](telegram.md#with-your-account-telegramchannelmtproto).

## WordPress application passwords

`cms.wordpress.api` and `cms.wordpress.hybrid` can read data that is closed to anonymous readers with
an application password of a WordPress account (Users → Profile → Application Passwords in WordPress).

1. Create the application password for a separate account with the least role that can
   read what you need. The run warns about this, since wparc gets all the rights of the
   account.
2. Add it once, in your own terminal, with the site it is for (see
   [Where a secret may go](#where-a-secret-may-go)):

   ```bash
   maruvan auth add app_password --label blog --host blog.example.org
   ```

   Type the login and the password when it asks; the password is not shown. It is kept in
   [the keyring of your system](#the-keyring-of-your-system).
3. Name it in the strategy options and list it in the project:

   ```yaml
   credentials:
     - app_password:blog
   strategy:
     id: cms.wordpress.api
     options:
       app_password: app_password:blog
   ```

The password is sent only over HTTPS. When a run finds no password, it exits with code 4 and
prints the command. wparc gets the login through a temporary netrc file, never
in its command line.

## API keys

`cloud.gdrive.public` works without a key, but a Google API key gives complete folder
listings, sizes before the run and checked checksums.

1. Create an API key in a Google Cloud project with the Drive API enabled.
2. Add it once, in your own terminal, with the address of the Drive API (see
   [Where a secret may go](#where-a-secret-may-go)):

   ```bash
   maruvan auth add api_key --label drive --host www.googleapis.com
   ```

   Type or paste the key when it asks; it is not shown. It is kept in
   [the keyring of your system](#the-keyring-of-your-system).
3. List it in the project:

   ```yaml
   credentials:
     - api_key:drive
   ```

   In `mode: auto` (the default) the strategy takes the only `api_key` reference of
   `credentials`; the option `api_key: api_key:drive` names it explicitly.

The key goes to Google as the `key=` query parameter and is masked in WARC and messages.
When a run finds no key, it exits with code 4 and prints the command.

## The keyring of your system

`maruvan auth add` keeps an application password, an API key and the passphrase of a
certificate key in the keyring of the operating system (since 0.2): the
Keychain on macOS, the Credential Manager on Windows, the Secret Service (GNOME Keyring,
KeePassXC) or KWallet on Linux. The entry is named `maruvan/app_password:blog`. The credentials
folder has only a reference to it, with the sites and dates.

- **Every run on this computer finds it**, also those of `maruvan worker` and of an AI
  assistant through the [MCP server](ai-agents.md).
- **What it protects from**: somebody who reads your disk or a backup, and other users of the
  computer. Programs that run as you can ask the keyring too. On macOS an entry trusts the
  Python that made it, not Maruvan alone.
- **The system may ask you** to unlock the keyring or to allow access, for example after an
  update of Python. A run waits for two minutes, then exits with code 4.
- **From a password manager**: `--secret-stdin` reads the secret from stdin, as one line.
- **A new password**: run the same command with `--replace`. Enter instead of the login keeps
  the one saved earlier, for example to change only the sites.

### Without the keyring

A server or a container usually has no keyring. The command says so and saves only the sites.
Press Enter at its question, or add `--no-keyring`, to do the same anywhere. Then give the
secret to each run in the variable `MARUVAN_CRED_<NAME>`, where `<NAME>` is the label in upper
case with other characters replaced by `_`: `LOGIN:PASSWORD`, the key or the passphrase. Read
it without echo, so it stays out of the shell history:

```bash
read -rs MARUVAN_CRED_BLOG && export MARUVAN_CRED_BLOG
```

Or put it into a file only you can read and set `MARUVAN_CRED_BLOG_FILE` to its path (not for
the passphrase of a certificate key). These variables win over the keyring.

## Where a secret may go

An application password or an API key is sent only to the sites you named (since 0.2).
Do it once for each secret:

```bash
maruvan auth add app_password --label blog --host blog.example.org
```

A project file names a credential and a site, and it may come from somebody else: an agent,
a colleague, an [imported package](../reference/cli.md#maruvan-import). Without this step a
project could send your password to a site of its own.

- **Not named yet, or another site**: the run exits with code 4, prints the command and
  sends nothing. Check the site in the message before you run the command.
- **Several sites**: repeat `--host`. `*.example.org` means all subdomains of
  `example.org`, without `example.org` itself. To change the list, add `--replace`. A
  password in the keyring does not follow to a new site by itself: the command asks you in the
  terminal, and without a terminal it is refused.
- **Only for some strategies**: `--strategy cms.wordpress.api` keeps the credential to that
  strategy. `maruvan auth login` takes it too.
- **The certificate of the site is checked.** The secret is not sent when the project has
  `network.tls_verify: false`. For a site with a private CA, set `network.ca_bundle` to its
  certificate, a file outside the storage.
- **A browser profile** is not used when the project turns the certificate check off and
  also sends its requests through `network.proxy` or `network.host_overrides`: that server
  could read the cookies of your login.
- **`${MARUVAN_CRED_…}` in a project file** is an error. Other variables can be read: look
  through a project file of somebody else before you run it.

## Secret headers

Some sites and APIs want a token in a header of their own, such as `X-Auth-Token`.
Maruvan has no kind of credentials for it: send it with `network.headers`, take the value
from the environment and list the header in `network.mask_headers` (project format 1.2):

```yaml
maruvan: "1.2"
# ...
network:
  headers:
    X-Auth-Token: "${SITE_TOKEN}"
  mask_headers: [X-Auth-Token]
```

- **The value stays out of the file.** A listed header whose value is written in the file,
  or comes from `${VAR:-default}`, is refused by `maruvan project validate` and
  `maruvan run`.
- **Masked everywhere.** The header becomes `<masked>` in WARC requests and responses, in
  the metadata records of files and in the `warcinfo` list of request headers. Its name is
  added to the masked headers of `warcinfo` and the manifest.
- **Cookies are masked too.** Under `mask_cookies: auto`, a capture that sends a listed
  header counts as one with credentials.
- **Response headers too.** List a header the server returns, such as `X-Upload-Token`,
  and it is masked in responses.

## List and remove

```bash
maruvan auth list
```

`maruvan auth list` shows browser profiles, client certificates, Telegram sessions and
imported cookies with their non-secret details (hosts, expiry, dates), never the secrets. For application
passwords and API keys it shows the sites and where the secret is: in the OS keyring or in a
variable.

```bash
maruvan auth logout browser_profile:work
```

`maruvan auth logout` deletes a profile with its login, a certificate or imported cookies from
this computer. It accepts `KIND:NAME` or a bare profile name. It does not end the session on the
site: log out on the site first if that matters. An application password or an API key is
deleted with its sites, from the keyring too; so is the passphrase of a certificate key.

```bash
maruvan auth logout telegram:main
```

For a Telegram session, `maruvan auth logout` ends the session on Telegram's side, then
deletes the folder. If the session was already ended in the Telegram app, or Telegram cannot
be reached, `--local-only` only deletes the folder.

## Where credentials live

By default, in the `credentials` folder of the Maruvan user data folder; the variable
`MARUVAN_CREDENTIALS_DIR` moves it. See
[storage and environment](../reference/storage-and-environment.md).

## Not supported yet

OAuth tokens, API keys of other services and
logins for other strategies (FTP accounts, password-protected Nextcloud shares) are
described in the [technical specification](../02-technical-specification.md) (in Russian).
They are not built yet, see the [roadmap](../roadmap.md).

## Related

- [Websites and web pages](websites.md)
- [Safety and ethics](../concepts/safety-and-ethics.md)
- [Project file: `credentials`](../reference/project-file.md#credentials)
- [`maruvan auth login`](../reference/cli.md#maruvan-auth-login)
