# Credentials

Maruvan keeps credentials on the user's computer, in folders only their OS user can open and in
the keyring of the operating system.
A project refers to them by name in `credentials` (`kind:name`), never by value. Listing a
credential makes the capture mask cookies in WARC.

**You never handle a secret.** Do not ask the user to tell you a password, code, token, key
or cookie, and do not type one anywhere: not into a browser window, not into a project, not
into `--set`, not into an environment variable, not into a URL. If the user pastes a secret
into the chat, do not use it or repeat it, and tell them to log in themselves instead.

## Browser login (sites behind the user's own account)

For `web.page.browser`, the user logs in once in a visible browser with a separate profile:

```bash
maruvan auth login browser --label NAME --url LOGIN_URL
```

- Give the user this command to run in their own terminal. Running it opens a browser
  window where the user types their password; the command waits until they close the window.
  If you start it for them, do not touch the window.
- `--browser` picks Chrome, Edge or Chromium; `--timeout` closes the window after a time.
- The project then lists `browser_profile:NAME` in `credentials` and sets the strategy
  option `profile: browser_profile:NAME`.
- Before the login, tell the user that the capture acts as their account: a site may limit
  or close an account that automation uses, and its terms apply. Suggest a separate account
  made for archiving. The plan repeats this warning; show it.
- Detection runs without the login, so a page behind it usually comes back as
  `availability: blocked` with no candidates, and `maruvan project new` exits with code 2.
  Write the project by hand from
  [../examples/projects/page-browser-login.yaml](../examples/projects/page-browser-login.yaml)
  (target `type: web.page`, `scope: page`), then validate it.
- Check that the login exists with `maruvan auth list --json` before the dry run.
- Only the user's own account, only what they may access. Do not help log in to someone
  else's account or get past a login wall.

Exit code 4 with "no browser profile" means the login was not done yet: give the user the
command above.

## Telegram login (channels, groups and chats through the user's account)

For `telegram.channel.mtproto`, the user logs in once with their Telegram account:

```bash
maruvan auth login telegram --label NAME
```

- Give the user this command to run **in their own terminal**. It asks for the API keys from
  my.telegram.org, then for the phone number, the login code and the 2FA password at its own
  prompts. It does not take them as arguments and refuses to run without a terminal. Do not
  start it for the user.
- **Never ask for the login code, the phone number or the 2FA password, and never type them
  anywhere.** Whoever has the code has the account. If the user sends one in the chat, do
  not use or repeat it; tell them to type it only into the command in their terminal.
- The session stays in a folder only the user's OS account can open. The project lists
  `telegram:NAME` in `credentials`; detection and `project new` do not add it.
- Say before the first run that the work goes through their account, that Telegram can limit
  or ban accounts that read a lot (a separate account is safer), and that the Telegram API
  terms apply.

Exit code 4 with "no Telegram login" or "no longer valid" means the user has to log in (again)
with the command above.

## Client certificates (sites that ask for a TLS certificate)

```bash
maruvan auth add client_cert --label NAME --cert CERT.pem --key KEY.pem --host portal.example.org
```

The user runs it: an encrypted key asks for its passphrase, which goes to the keyring of the
operating system. The project lists `client_cert:NAME` in `credentials`.

## WordPress application passwords

`cms.wordpress.api` can read data that is closed to anonymous readers with an application
password of a WordPress account (Users → Profile → Application Passwords). The secret is
never in the project and never passes through you:

- The user creates the application password for a separate account with the least role
  that can read what they need. The run warns about this.
- The user adds it once, in their own terminal, with the site it is for:
  `maruvan auth add app_password --label NAME --host blog.example.org`. The command asks for
  the login and the password and keeps them in the keyring of the operating system. Without
  it, or for another site, the run exits with code 4 and prints the command. Show the user the
  command and the site and let them run it: this is where they type the password and decide
  who gets it. Run by you, without a terminal, it cannot ask. Never use `--secret-stdin`.
- On a computer without a keyring the command says so. The user then sets the environment
  variable `MARUVAN_CRED_<NAME>` to `LOGIN:PASSWORD` in their own shell, or puts that line into
  a file only they can read and sets `MARUVAN_CRED_<NAME>_FILE` to its path. `<NAME>` is NAME in
  upper case with other characters as `_`. Tell the user; do not set it.
- The project sets the strategy option `app_password: app_password:NAME` and lists
  `app_password:NAME` in `credentials`.
- HTTPS only. Exit code 4 that says the keyring is locked or did not answer means the user
  has to unlock it or allow the access their system asks for.
- When the user says it is done, go on with the dry run and the run as usual. If they set a
  variable and the run still exits with code 4, the variable is only in their terminal: give
  them the `maruvan run` command to run there.

`maruvan auth list` shows the sites of an application password and where it is kept, never the
password.

## API keys (Google Drive with a key)

`cloud.gdrive.public` works without a key; a Google API key gives complete folder listings
and checked checksums. The project lists `api_key:NAME` in `credentials`. The user runs once,
in their own terminal, `maruvan auth add api_key --label NAME --host www.googleapis.com` and
types the key there. Without a keyring they set `MARUVAN_CRED_<NAME>` (or
`MARUVAN_CRED_<NAME>_FILE`, a file with the key) in their own shell instead. Exit code 4 prints
the command that is missing: tell the user, do not run it for them.

## Look and clean up

```bash
maruvan auth list --json
maruvan auth logout NAME
```

`auth list` shows profiles, certificates and Telegram logins without secrets: use it to
check that a login exists. `auth logout` deletes a profile or certificate, or ends a Telegram
session (`maruvan auth logout telegram:NAME`): only when the user asks for it.

## What is not supported

Google or Microsoft logins, other API tokens and share passwords have no login command
in this version unless `maruvan auth --help` lists one. When a resource needs them,
say that it cannot be saved with a login yet and offer what is possible without one.
