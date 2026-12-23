# maruvan-replay

[ReplayWeb.page](https://replayweb.page) of Webrecorder for
[Maruvan](https://github.com/maruvan/maruvan): `maruvan view` shows a saved website with it,
without a network. Install it with the extra `view`:

```bash
uv tool install "maruvan[view]"
```

The package holds the files `ui.js` and `sw.js` of the npm package `replaywebpage`, not
changed, and no code of Maruvan. Maruvan does not import it: a local server sends these files
to your browser, on an address of their own.

## License and source

ReplayWeb.page and its service worker wabac.js are © Webrecorder Software, under the GNU
Affero General Public License, version 3 or later (`LICENSE`). `replaywebpage.json` names the
versions, their checksums and the source of exactly these versions:

- ReplayWeb.page 2.5.8:
  <https://github.com/webrecorder/replayweb.page/tree/2aa0a4a3903a5728f1fd1f773ba9f46508c8fbf1>
- wabac.js 2.28.3:
  <https://github.com/webrecorder/wabac.js/tree/109e67fb297d7526a8da4a94c168aa839209f0f0>

The other packages of Maruvan are under MIT OR Apache-2.0.
