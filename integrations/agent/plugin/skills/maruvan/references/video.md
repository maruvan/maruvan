# Videos, channels and playlists

`video.ytdlp` saves a video, all videos of a channel or a playlist, with covers, subtitles, descriptions and
comments, through the external tool yt-dlp. Detection knows the addresses of YouTube, VK Video, RuTube, OK.ru, Vimeo,
Dailymotion and Twitch: `video`, `video.channel`, `video.playlist`. An address of a video that was opened from a playlist
gives both; `--scope playlist` takes the list. For another site that yt-dlp knows, write the project by hand with
`type: video` and `id: video.ytdlp`.

## Before the run

- **The tool.** `maruvan tools status yt-dlp --json`. When it is missing, `maruvan tools install yt-dlp` shows the plan and
  exits with code 2; run it again with `--yes` only after the user agrees to that plan. When it is older than
  60 days, offer `maruvan tools update yt-dlp` in the same way: an old version often cannot read a site.
- **ffmpeg.** Without it YouTube gives only low quality; the plan warns. Maruvan does not install it: pass the hint of
  `maruvan tools status ffmpeg --json` to the user, and ask whether to go on without it.
- **Size.** Read `estimate` of the dry run: `videos` and `bytes`. The size of a list is a guess from the
  durations: say so. A channel takes tens or hundreds of gigabytes. Propose `quality` (`720p`, `audio`), `date_from`,
  `max_videos` or `max_total_bytes`.
- **What an address holds.** A channel of YouTube is its videos, Shorts and broadcasts; its playlists are at `/playlists`.
  Dailymotion gives only the newest 1000 videos of a user: the capture of a longer list is `partial`, and running it again
  does not help.
- **Time.** Comments take long for videos that have thousands; `max_comments: 0` leaves them out.

Example: [../examples/projects/video-channel.yaml](../examples/projects/video-channel.yaml).

## Outcome

- `complete`: everything that the site gives this user is there. `coverage.skipped` names what it does not give:
  private videos, those for members or behind a login, DRM, broadcasts that have not ended, removed videos.
- `partial` (exit code 3): read `message` and `coverage.skipped`. Some videos failed, subtitles or covers did not come,
  or a limit stopped the run.
- Exit code 7: the site takes the computer for a robot or limits requests. Stop. The same command goes on some hours
  later. Never look for a way around the check, and never propose a proxy to pretend another country.
- Exit code 4: yt-dlp is missing, or the video needs a login. The user exports the cookies and adds them in their own
  terminal, see [credentials.md](credentials.md). Tell them that a site may block an account that downloads much.
- Many videos in a row that yt-dlp could not read: update it after the user agrees, then run the same command. It asks for
  those videos again.

## Save it again

`maruvan run NAME --incremental --json` asks only for new videos and those with another title. New comments and counters of old
videos come only with a full capture.
