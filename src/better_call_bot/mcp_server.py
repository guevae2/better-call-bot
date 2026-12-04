"""MCP App stdio server entrypoint (`bcb-mcp`). Phase 1 core stub."""

from __future__ import annotations

import sys

from better_call_bot import __version__


def main() -> int:
    """Entrypoint stub for Phase 3 Morning Review MCP App server."""
    print(
        f"bcb-mcp v{__version__}-core: MCP App server is scheduled for Phase 3.",
        file=sys.stderr,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
