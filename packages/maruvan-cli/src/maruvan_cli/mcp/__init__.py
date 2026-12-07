"""MCP server of Maruvan: ``maruvan mcp`` (FR-AGT-20…25, ADR-0028).

The MCP SDK is the optional extra ``maruvan[mcp]``: ``server`` imports it, ``jobs`` does
not. Without the extra, ``maruvan mcp`` stops with exit code 4 and says how to install it.
"""

from __future__ import annotations

import importlib.util

INSTALL_HINT = (
    "uv tool install 'maruvan[mcp]' (or pip install 'maruvan[mcp]'; uv sync in a checkout)"
)


def sdk_available() -> bool:
    """True when the MCP SDK of the ``mcp`` extra is installed."""
    return importlib.util.find_spec("mcp") is not None
