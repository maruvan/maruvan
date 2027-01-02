# Videos, channels and playlists

[Русская версия](../ru/guides/video.md)

New in 0.7. The strategy `video.ytdlp` saves a video, all videos of a channel or a playlist: the files,
the covers, the subtitles, the descriptions and the comments. It runs
[yt-dlp](https://github.com/yt-dlp/yt-dlp), which reads YouTube, VK Video, RuTube, OK.ru, Vimeo,
Dailymotion, Twitch and hundreds of other sites.

Save only what you may save: your own videos, videos with a free license, or what the law and the rules of
the site let you copy.

## Before the first capture

Install yt-dlp. Maruvan shows the version and the size, and asks:

```bash
maruvan tools install yt-dlp
```

It comes with Deno, a JavaScript runtime that YouTube needs: together about 150 MB.

Install ffmpeg too, with the package manager of your system. YouTube and some other sites give the picture and
the sound apart, and ffmpeg joins them. Without it you get a video only in low quality.

```bash
maruvan tools status ffmpeg
```

**Update yt-dlp once a month, and whenever videos stop coming.** Sites change, and an old version
cannot read them any more. Maruvan never updates it by itself; `maruvan tools status` and the plan of a
capture say when it is older than 60 days.

```bash
maruvan tools update yt-dlp
```

## Quick example

```bash
maruvan project new https://www.youtube.com/@example -o example-channel.yaml
```

```bash
maruvan run example-channel.yaml --dry-run
```

```bash
maruvan run example-channel.yaml
```

Maruvan recognizes the address of a video (`video`), a channel (`video.channel`) and a playlist
(`video.playlist`), and drops what only tracks or plays, such as `si` and `t`. The address of a video that was
opened from a playlist is the video; add `--scope playlist` to save the whole list.

The dry run asks for the list and downloads nothing. A list gives the length of the videos and not their size, and some
sites, such as VK Video and RuTube, do not give it at all. The size is a guess then: an hour in 1080p takes about 1.3 GB.

**What works changes.** It depends on the site and on the version of yt-dlp. Early in 2027, for example, Vimeo gave videos
only after a login, and channels of VK Video could not be read. Try one video before you plan a large capture.

## The project file

```yaml
maruvan: "1.0"
kind: project
name: example-channel
title: Example channel
description: The talks of the Example channel in 720p.
target:
  url: https://www.youtube.com/@example/videos
  type: video.channel
  scope: channel
strategy:
  id: video.ytdlp
  options:
    quality: 720p
    date_from: 2026-01-01
    max_total_bytes: 50GB
```

- `quality`: `best` (the default), `2160p`, `1440p`, `1080p`, `720p`, `480p`, `360p`, or `audio` for the sound
  alone. A video without that size comes in the next smaller one.
- `subtitles`: the subtitles that somebody made, in all languages. `auto_subtitles`: the automatic ones, only in
  the language of the video and only when it has no others in that language.
- `max_comments`: up to 1000 for each video; `0` saves none, `null` all of them. Many comments take long: the
  site gives them in small portions. Not every site gives comments.
- `date_from`, `date_to`: only videos of these days.
- `max_videos`: stop after so many videos, in the order of the list. A channel has the newest first.
- `max_file_bytes`: skip larger videos. `max_total_bytes`: stop before the files take more than this. When a site does not give
  the size, the last video may go over it.

An address of a channel on YouTube is its videos, Shorts and broadcasts. Add `/videos`, `/shorts` or `/streams` to save
only that part. `/playlists` saves the playlists of the channel with all their videos.

Dailymotion gives only the newest 1000 videos of a user. A longer list makes the capture `partial`, and the videos that are not
in it are not taken for deleted.

**Another site.** Maruvan recognizes only the sites named above by their address. For any other site that yt-dlp
[knows](https://github.com/yt-dlp/yt-dlp/blob/master/supportedsites.md), write the project file by hand, with
`type: video` and `id: video.ytdlp`.

## What is saved

| Path | Contents |
|---|---|
| `data/files/2026-12-02 Title [ID].mp4` | The video as the site gives it, never coded again |
| `data/files/… [ID].jpg`, `… [ID].en.vtt` | The cover and the subtitles |
| `data/raw/yt-dlp/videos/*.info.json` | What yt-dlp knows of each video: description, chapters, tags, counters, comments |
| `data/raw/yt-dlp/lists/*.info.json` | The channel or playlist with its list of videos |
| `data/raw/yt-dlp/videos.jsonl` | One line per video: its files, or why it is not there |
| `data/logs/yt-dlp.log` | What yt-dlp said |
| `data/normalized/entities.jsonl.gz` | `channel`, `playlist`, `video`, `media` (the files) and `comment` |

The `info.json` of yt-dlp has cookies and addresses with your IP address. Maruvan takes them out before it saves the
file. There is no WARC: yt-dlp makes the requests itself.

`maruvan serve` opens the capture as [a grid of videos](interface.md#watch-videos) with a player, subtitles, chapters and
comments. [`maruvan view`](export.md#view-a-capture) shows it as plain pages.

## Videos that do not come

- **The site does not give it**: a private video, one for members or for those who are logged in, one with DRM,
  a broadcast that has not ended, one that was removed. It is left out with the reason, and the capture stays
  `complete`.
- **It failed**: closed in your country, an error of the site, something that yt-dlp could not read. The capture is
  `partial` (exit code 3). So is one without some of the subtitles or covers.
- **The site asks whether you are a robot, or limits requests** (exit code 7): the capture stops and keeps what it
  has. Run the same command some hours later, or from another network. Save big channels slowly: lower
  `network.per_host_rps`.
- **Five videos in a row that yt-dlp cannot read**: the capture stops. Update yt-dlp and run the same command; it
  asks for these videos again.

An interrupted capture goes on with the same video, from the part of the file that is there.

Maruvan does not go around a protection: no DRM, no pretended country, no answers to checks for robots.

## Save the channel again

```bash
maruvan run example-channel.yaml --incremental
```

Such a run reads the list as a whole and asks only for new videos and for those with another title. New comments
and new counters of old videos come only with a full capture, and so does a better quality. VK Video and Dailymotion give no
titles in their lists, so Maruvan asks for every video there, and downloads only the files that changed.

A video that is no longer in a channel or a playlist that was read to its end is shown as deleted in the
[history of the project](../reference/storage-and-environment.md#history-of-a-project) after two captures did not find it. The files stay in the captures that
have them. An empty list does not count: an old yt-dlp may give one of a channel that has videos.

## Videos that need a login

Save your own playlists, or videos that only members see, with the
[cookies of your browser](logins-and-certificates.md#cookies-from-your-browser):

```bash
maruvan auth add cookies --label tube --file cookies.txt --host www.youtube.com
```

```yaml
credentials:
  - cookies:tube
```

yt-dlp gets only the cookies of the hosts that you name, in a temporary file that is deleted after the run.
**A site may block an account that downloads much.** Use one that you can afford to lose, and do not publish
captures of videos that are not public.

## Limits

- No broadcasts while they go on: capture them when they are over.
- No chat of a broadcast.
- Only the original sound when a video has several languages.
- `robots.txt` does not apply: yt-dlp asks for the videos that you named.

## Related

- [Interrupted and large captures](large-captures.md)
- [Watch videos in the interface](interface.md#watch-videos)
- [RSS and Atom feeds, podcasts](feeds.md)
- [Options of `video.ytdlp`](../reference/strategies.md#videoytdlp)
