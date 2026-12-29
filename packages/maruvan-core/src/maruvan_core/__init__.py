"""Maruvan core library."""

__version__ = "0.6.0.dev0"

PROJECT_FORMATS: tuple[str, ...] = ("1.0", "1.1", "1.2", "1.3")
"""Versions of the project file format this release reads."""

PROJECT_URL = "https://github.com/maruvan/maruvan"
"""Home page of the project, named in the default ``User-Agent``."""

USER_AGENT = f"Maruvan/{__version__} (+{PROJECT_URL})"
"""Default ``User-Agent``: says which tool asks and where to read about it (FR-NET-04)."""
