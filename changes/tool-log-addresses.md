### Fixed

- **A line in the output of an external tool no longer ends the capture** when it has text that looks like an address and is
  none, such as `https://[`. The capture failed with `Invalid IPv6 URL`. Passwords and keys in such text are masked as before.
