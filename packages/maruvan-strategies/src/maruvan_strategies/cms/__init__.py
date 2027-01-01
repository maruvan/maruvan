"""Content management systems: how to recognize one, and how to crawl its sites (FR-DET-14,
FR-DET-16, ADR-0063).

A profile is a YAML file with the signs of a system and the rules for a crawl of its sites. The
rules only leave out what has no content of its own: logins, editing, searches and the same page
once more for the printer. Profiles come from three places, as ignore sets do:

* built-in ones in the ``profiles`` directory of this package;
* plugins, through the ``maruvan.crawl_profiles`` entry point group;
* the project: ``crawl_profile`` ending in ``.yaml`` is a file next to ``project.yaml``.
"""

from .profile import Profile, available, is_file, load, load_file
from .signs import READ, Found, recognize

__all__ = ["READ", "Found", "Profile", "available", "is_file", "load", "load_file", "recognize"]
