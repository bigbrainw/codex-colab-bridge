"""Command line and default stdio entry point."""

import argparse
import asyncio
import json
import sys
from pathlib import Path

from . import VERSION, BridgeError
from .local import Workspace, connection_status, prepare, serve


async def doctor(workspace, *, redact=False):
    from importlib.metadata import version

    from .frontend import Frontend
    from .server import LOCAL

    async with Frontend().listen() as tab:
        listeners = tab.addresses
    status = await workspace.request("status")
    if redact:
        # Only allow fields useful for reproducing a pairing issue. Avoid passing
        # through paths, identifiers, listener ports or free text from older daemons.
        public_fields = (
            "version",
            "state",
            "connected",
            "tcp_connections",
            "upgrade_requests",
            "websocket_upgrades",
            "tool_count",
            "tool_revision",
            "operation_in_progress",
        )
        status = {name: status[name] for name in public_fields if name in status}
    return {
        "bridge_version": VERSION,
        "python": sys.version.split()[0] if redact else sys.executable,
        "platform": sys.platform,
        "dependencies": {n: version(n) for n in ("mcp", "websockets", "anyio", "jsonschema")},
        "loopback_bind_ok": listeners,
        "startup_tools": list(LOCAL),
        "status": status,
    }


async def run(args):
    workspace = Workspace(args.workspace)
    if args.command is None:
        from .server import stdio

        return await stdio(workspace)
    if args.command == "_serve":
        return await serve(workspace)
    if args.command == "doctor":
        result = await doctor(workspace, redact=args.redact)
    elif args.command == "pair":
        result = await prepare(workspace, args.copy)
        print(result["instructions"])
        return
    elif args.command == "status":
        result = await connection_status(workspace, args.wait)
    else:
        result = await workspace.request(args.command)
    print(json.dumps(result, indent=2, ensure_ascii=False))


def main():
    parser = argparse.ArgumentParser(
        description="Colab MCP for Codex. Without a command, serve MCP over stdio."
    )
    parser.add_argument(
        "--workspace", type=Path, default=Path.cwd(), help="Use this exact working directory"
    )
    parser.add_argument("--version", action="version", version=VERSION)
    sub = parser.add_subparsers(dest="command", metavar="{pair,status,tools,stop,doctor}")
    pair = sub.add_parser("pair", help="Start or reuse a local notebook pairing")
    pair.add_argument("--copy", action="store_true", help="Copy the private code to the Mac clipboard")
    status = sub.add_parser("status", help="Check the notebook handshake without starting anything")
    status.add_argument("--wait", type=int, default=0, choices=range(46), metavar="0..45")
    sub.add_parser("tools", help="Show the current notebook tools and schemas")
    sub.add_parser("stop", help="Close this local connection, leaving the notebook runtime alone")
    diagnostic = sub.add_parser("doctor", help="Check imports, loopback binding and connection status")
    diagnostic.add_argument(
        "--redact",
        action="store_true",
        help="Omit local paths, port, connection ID and free-form errors for issue reports",
    )
    sub.add_parser("_serve")
    try:
        asyncio.run(run(parser.parse_args()))
    except (BridgeError, ImportError, OSError) as exc:
        print(f"colab-mcp: {exc}", file=sys.stderr)
        raise SystemExit(1) from None
    except KeyboardInterrupt:
        raise SystemExit(130) from None
