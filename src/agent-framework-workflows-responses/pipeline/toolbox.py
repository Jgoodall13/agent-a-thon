"""Foundry toolbox access, with a workaround for an MCP handshake mismatch (found 2026-12-08).

The problem: the Foundry toolbox endpoint accepts MCP's new `server/discover` handshake
(protocol 2026-07-28), then answers `tools/list` in the older 2025-11-25 shape, without
`cacheScope`, `ttlMs` and `resultType`. mcp 2.3 validates the answer against 2026-07-28 and
rejects it, so `FoundryToolbox` fails on connect with "3 validation errors for ListToolsResult".
Agent Framework (core 1.26 and 1.27) creates its `mcp.Client` in the default "auto" mode and
doesn't let us pass `mode`.

The workaround: every `mcp.Client` whose transport targets a Foundry `/toolboxes/` URL is
created with `mode="legacy"`. That's the initialize handshake, which the toolbox answers as
2025-11-25, consistently. Every other MCP server (Business Central direct, the knowledge base)
keeps "auto". Agent Framework looks up `mcp.Client` when it connects, and reconnects go through
the same constructor, so reconnects are covered too.

Remove it when the toolbox or Agent Framework is fixed: drop `install()` and check that
`FoundryToolbox` still lists tools.
"""

from typing import Any

import mcp

_OriginalClient = mcp.Client


def _transport_url(server: Any) -> str | None:
    """The URL a streamable-HTTP transport context manager was created with, if any."""
    url = (getattr(server, "kwds", None) or {}).get("url")
    if url is None:
        args = getattr(server, "args", None) or ()
        url = args[0] if args else None
    return str(url) if url is not None else None


class _ToolboxAwareClient(_OriginalClient):  # type: ignore[misc, valid-type]
    def __init__(self, *args: Any, **kwargs: Any) -> None:
        if "mode" not in kwargs:
            url = _transport_url(kwargs.get("server", args[0] if args else None))
            if url and "/toolboxes/" in url:
                kwargs["mode"] = "legacy"
        super().__init__(*args, **kwargs)


def install_toolbox_handshake_workaround() -> None:
    """Idempotent. Call once before any FoundryToolbox connects."""
    if mcp.Client is _OriginalClient:
        mcp.Client = _ToolboxAwareClient  # type: ignore[misc]
