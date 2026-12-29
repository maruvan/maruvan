### Fixed

- `telegram.channel.mtproto` gave up a file when its reference had expired, which happens in long runs and with
  large files. The message is asked for again now, as the documentation says, and the download goes on where it
  stopped. Such files were reported as failed, and the capture was partial; a new full capture gets them.
