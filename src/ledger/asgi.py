"""One process for the board and MCP: `/mcp` goes to the MCP server (behind the bearer token),
everything else to the board. `ledger serve` runs this; `LEDGER_SERVE_MCP=false` leaves MCP out.
"""

from __future__ import annotations

from typing import ClassVar


class Combined:
    def __init__(self, board, mcp, lifespan):
        self.board, self.mcp, self.lifespan = board, mcp, lifespan

    async def __call__(self, scope, receive, send):
        if scope["type"] == "lifespan":
            # The MCP app's lifespan runs its session manager; the board has none of its own.
            return await self.lifespan(scope, receive, send)
        path = scope.get("path", "")
        if path == "/mcp" or path.startswith("/mcp/"):
            return await self.mcp(scope, receive, send)
        return await self.board(scope, receive, send)


class SecurityHeaders:
    """Headers on every response: no framing by other sites, no MIME sniffing, and no full URLs
    sent as the referrer."""

    HEADERS: ClassVar[list[tuple[bytes, bytes]]] = [
        (b"x-frame-options", b"DENY"),
        (b"content-security-policy", b"frame-ancestors 'none'"),
        (b"x-content-type-options", b"nosniff"),
        (b"referrer-policy", b"same-origin"),
    ]

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)

        async def with_headers(message):
            if message["type"] == "http.response.start":
                present = {k.lower() for k, _ in message.get("headers", [])}
                message.setdefault("headers", [])
                message["headers"] = list(message["headers"]) + [
                    (k, v) for k, v in self.HEADERS if k not in present
                ]
            await send(message)

        return await self.app(scope, receive, with_headers)


class PageRead:
    """A page read works out each client's day, tracker and settings once (#105): for GET and
    HEAD. Anything written meanwhile is seen at once (see `kept`)."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope.get("method") not in ("GET", "HEAD"):
            return await self.app(scope, receive, send)
        from .kept import page_read

        with page_read():
            return await self.app(scope, receive, send)


def create_app(with_mcp: bool | None = None):
    from .config import settings
    from .web.app import app as board

    board = PageRead(board)
    if with_mcp is None:
        with_mcp = settings().serve_mcp
    if not with_mcp:
        return SecurityHeaders(board)
    from .mcpserver import BearerGate, build, starlette_app

    inner = starlette_app(build())
    return SecurityHeaders(Combined(board, BearerGate(inner), inner))
