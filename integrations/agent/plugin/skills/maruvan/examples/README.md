# Examples

Sessions:

- [session-website.md](session-website.md): a whole site, from detection and the choice of a
  strategy to the report.
- [session-ambiguous-link.md](session-ambiguous-link.md): a link with several options; the
  agent asks before going on.

Project files in [projects/](projects/), all valid for `maruvan project validate`:

| File | Resource | Strategy |
|---|---|---|
| `website.yaml` | A whole site with caps and an exclusion | `web.site.http` |
| `section.yaml` | One section of a site | `web.site.http` |
| `wordpress.yaml` | A WordPress site as data, images only | `cms.wordpress.api` |
| `page-browser-login.yaml` | A page behind the user's own login | `web.page.browser` |
| `telegram.yaml` | A public channel, one year, text only | `telegram.channel.preview` |
| `mediawiki.yaml` | A MediaWiki, current revisions | `wiki.mediawiki.api` |
| `podcast.yaml` | A podcast from its feed, capped | `feed.rss` |
| `video-channel.yaml` | The videos of a channel since a date, capped | `video.ytdlp` |
| `s3-bucket.yaml` | A public bucket, filtered and capped | `storage.s3.public` |
| `takeout.yaml` | A Google Takeout export next to the project | `import.google.takeout` |
| `mail.yaml` | A Thunderbird mail folder | `import.mail` |
| `web-archive.yaml` | A folder of WARC files from another program | `import.warc` |
| `website-mirror.yaml` | A website that HTTrack saved as files | `import.mirror` |
| `telegram-export.yaml` | One chat of a Telegram Desktop export | `import.telegram_desktop` |
| `wparc-output.yaml` | A WordPress site that wparc saved without Maruvan | `import.wparc` |

Option names in these files are valid for this version. For another version, check them
against `options_schema` in `maruvan describe --json`.
