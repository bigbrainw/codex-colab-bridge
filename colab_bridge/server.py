"""Codex-facing MCP tools. Stable entry points survive cached tool lists."""

import asyncio
import contextlib
import logging

from jsonschema import ValidationError, validate
from mcp import types
from mcp.server import NotificationOptions, Server
from mcp.server.stdio import stdio_server

from . import FRESH_TAB_HELP, NOT_PAIRED, VERSION, BridgeError
from .local import prepare

OPEN = "open_colab_browser_connection"
STATUS = "get_colab_connection_status"
TOOLS = "get_colab_notebook_tools"
CALL = "call_colab_tool"


def tool(name, description, properties, required=()):
    return types.Tool(
        name=name,
        description=description,
        inputSchema={
            "type": "object",
            "properties": properties,
            "required": list(required),
            "additionalProperties": False,
        },
    )


LOCAL = {
    t.name: t
    for t in (
        tool(
            OPEN,
            (
                "Use this when asked to connect to Colab. Reuse this directory's paired notebook or "
                "prepare a private code on the Mac clipboard. The state awaiting_pairing means the "
                "listener is ready for user approval. Relay the instructions immediately, then check "
                "get_colab_connection_status(wait_seconds=30). "
                "Calling this again copies the same pending code by default. "
                "A read-only token can be stale. Use a new tab (⌘T) with a clean notebook URL."
            ),
            {
                "copy_to_clipboard": {
                    "type": "boolean",
                    "default": True,
                    "description": "Replace the clipboard with the code if pairing is needed.",
                }
            },
        ),
        tool(
            STATUS,
            (
                "Check a Colab connection, optionally waiting for user pairing. Connected means the notebook "
                "completed MCP initialization and tool discovery. It says nothing about runtime allocation."
            ),
            {"wait_seconds": {"type": "integer", "minimum": 0, "maximum": 45, "default": 0}},
        ),
        tool(
            TOOLS,
            (
                "List the paired Colab notebook's actual tools, their input schemas, and connection_id. "
                "Use call_colab_tool if the client cached its startup tools. Recheck on reconnect."
            ),
            {"refresh": {"type": "boolean", "default": False}},
        ),
        tool(
            CALL,
            (
                "Invoke one tool advertised by get_colab_notebook_tools on that same connection. "
                "Use its exact input schema. Only edit or execute when authorized. "
                "Do not replay calls after an unknown outcome."
            ),
            {
                "connection_id": {"type": "string", "minLength": 1},
                "tool_name": {"type": "string", "minLength": 1},
                "arguments": {"type": "object"},
            },
            ("connection_id", "tool_name", "arguments"),
        ),
    )
}


def failure(message):
    return types.CallToolResult(isError=True, content=[types.TextContent(type="text", text=message)])


def make_server(workspace):
    watcher = None
    last_notified = None

    @contextlib.asynccontextmanager
    async def lifespan(_server):
        try:
            yield {}
        finally:
            if watcher is not None:
                watcher.cancel()
                await asyncio.gather(watcher, return_exceptions=True)

    server = Server(
        "ColabMCP",
        version=VERSION,
        lifespan=lifespan,
        instructions=(
            "When asked to connect to Colab, use open_colab_browser_connection. If prompted, "
            "relay the pairing instructions immediately. Verify with get_colab_connection_status. "
            "Once connected, get_colab_notebook_tools and call_colab_tool work even if tools/list is cached. "
            "A successful connection does not authorize notebook changes or execution."
        ),
    )
    advertised = {}

    def revision(state):
        if state.get("connection_id"):
            return state["connection_id"], state.get("tool_revision")
        return None

    async def notify(session, state):
        nonlocal last_notified
        marker = revision(state)
        if marker != last_notified:
            last_notified = marker
            with contextlib.suppress(Exception):
                await session.send_tool_list_changed()

    async def follow(session):
        # A second session may discover tools before any client starts a listener.
        # Check only for a local socket until one exists. The watch stream then
        # pushes changes without polling the notebook or resetting its idle timer.
        while True:
            with contextlib.suppress(BridgeError, OSError, ValueError):
                if workspace.sock.is_socket():
                    async for update in workspace.changes():
                        await notify(session, update)
            await notify(session, {})
            await asyncio.sleep(1)

    def subscribe():
        nonlocal watcher
        if watcher is None or watcher.done():
            watcher = asyncio.create_task(follow(server.request_context.session))

    @server.list_tools()
    async def list_tools():
        nonlocal last_notified
        available = list(LOCAL.values())
        advertised.clear()
        try:
            catalog = await workspace.request("tools")
            last_notified = revision(catalog)
            subscribe()
            for spec in catalog.get("tools", []):
                if spec["name"] not in LOCAL:
                    available.append(types.Tool.model_validate(spec))
                    advertised[spec["name"]] = catalog["connection_id"]
        except (BridgeError, OSError):
            # Status and pairing must stay discoverable even when a listener fails.
            pass
        return available

    @server.call_tool(validate_input=False)
    async def call_tool(name, arguments):
        try:
            if name in LOCAL:
                validate(arguments, LOCAL[name].inputSchema)
            if name == OPEN:
                result = await prepare(workspace, arguments.get("copy_to_clipboard", True))
            elif name == STATUS:
                result = await workspace.request("status", **arguments)
                if not result["connected"]:
                    if result["state"] == "not_started":
                        result["next_step"] = NOT_PAIRED
                    elif result["state"] == "handshaking":
                        result["next_step"] = "The tab reached this Mac. Wait for the MCP handshake."
                    elif result["last_error"]:
                        result["next_step"] = result["last_error"]
                    else:
                        result["next_step"] = (
                            "Waiting for a tab. Use Colab's Connect to a local Colab MCP server command "
                            "on this Mac and paste this directory's code. If the browser blocks local "
                            "access, stop and report the prompt. The pairing is still valid. "
                            f"{FRESH_TAB_HELP}"
                        )
            elif name == TOOLS:
                result = await workspace.request("tools", **arguments)
                if not result["connected"]:
                    return failure(NOT_PAIRED)
            else:
                if name == CALL:
                    params = arguments
                elif name in advertised:
                    params = {
                        "tool_name": name,
                        "connection_id": advertised[name],
                        "arguments": arguments,
                    }
                else:
                    return failure("Unadvertised tool. Check get_colab_notebook_tools.")
                reply = await workspace.request("call", **params)
                return types.CallToolResult.model_validate(reply)

            subscribe()
            await notify(server.request_context.session, result)
            if name == OPEN:
                return types.CallToolResult(
                    content=[types.TextContent(type="text", text=result["instructions"])],
                    structuredContent=result,
                )
            return result
        except BridgeError as exc:
            return failure(str(exc))
        except ValidationError:
            return failure("Invalid tool arguments. Check the tool's input schema.")
        except OSError:
            return failure(
                "The local Colab bridge is unavailable. Run colab-mcp doctor in this project."
            )

    return server


async def stdio(workspace):
    # Older SDKs log full request bodies for unsupported discovery probes.
    logging.disable(logging.WARNING)
    server = make_server(workspace)
    options = server.create_initialization_options(NotificationOptions(tools_changed=True))
    async with stdio_server() as (incoming, outgoing):
        await server.run(incoming, outgoing, options)
