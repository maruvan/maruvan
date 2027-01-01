### Added

- **Videos, channels and playlists** (`video.ytdlp`, ADR-0062). Give Maruvan the address of a video, a channel or a playlist
  of YouTube, VK Video, RuTube, OK.ru, Vimeo, Dailymotion or Twitch, and it saves the videos with their covers, subtitles,
  descriptions and comments. It runs yt-dlp, and ffmpeg for the best quality. You choose the quality, the days and the
  limits. An interrupted capture goes on with the same video, and `--incremental` asks only for new ones. Private videos and
  those with DRM are left out with the reason. See [the guide](docs/guides/video.md).
- **`maruvan tools install yt-dlp` and `maruvan tools update`** put the newest yt-dlp into the folder of Maruvan, with the JavaScript
  runtime that YouTube needs (FR-TOOL-04). `maruvan tools status` and the plan of a capture say when it is older than
  60 days. See [the command](docs/reference/cli.md#maruvan-tools-install).
- **`limits.max_items` of a project file counts the videos of a channel** (FR-JOB-16): it becomes `max_videos` there.
