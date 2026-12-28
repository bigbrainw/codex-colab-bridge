import asyncio
import contextlib
import json
import sys

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from websockets.asyncio.client import connect
from websockets.exceptions import ConnectionClosed

from colab_bridge.frontend import ORIGINS
from colab_bridge.local import ENTRY

GET = {
    "name": "get_cells",
    "description": "Read fixture cells",
    "inputSchema": {
        "type": "object",
        "additionalProperties": False,
        "properties": {"index": {"type": "integer"}},
    },
}
RUN = {
    "name": "run_code_cell",
    "description": "Simulate submission",
    "inputSchema": {
        "type": "object",
        "properties": {"index": {"type": "integer"}},
        "required": ["index"],
    },
}


def connect_tab(code, host="127.0.0.1", origin=ORIGINS[0], protocol="mcp", bearer=False):
    token, port = code.split("&")
    headers = {"Authorization": f"Bearer {token}"} if bearer else {}
    path = "/" if bearer else f"/?access_token={token}"
    return connect(
        f"ws://{host}:{port}{path}",
        origin=origin,
        subprotocols=[protocol],
        additional_headers=headers,
        open_timeout=2,
        close_timeout=1,
        proxy=None,
    )


class Notebook:
    """A tiny Colab-shaped MCP server that never touches a browser or runtime."""

    def __init__(self, tools=None, content="fixture", hold=False):
        self.tools = [GET, RUN] if tools is None else tools
        self.content = content
        self.hold = hold
        self.calls = []
        self.messages = []
        self.called = asyncio.Event()
        self.release = asyncio.Event()

    async def run(self, ws):
        try:
            async for data in ws:
                req = json.loads(data)
                method = req.get("method")
                self.messages.append(method)
                if method == "initialize":
                    result = {
                        "protocolVersion": req["params"]["protocolVersion"],
                        "capabilities": {"tools": {"listChanged": True}},
                        "serverInfo": {"name": "local-fixture", "version": "1.0"},
                    }
                elif method == "tools/list":
                    cursor = req.get("params", {}).get("cursor")
                    if len(self.tools) > 1 and not cursor:
                        result = {"tools": self.tools[:1], "nextCursor": "page-two"}
                    else:
                        result = {"tools": self.tools[1:] if cursor else self.tools}
                elif method == "tools/call":
                    self.calls.append(req["params"])
                    self.called.set()
                    if self.hold:
                        await self.release.wait()
                    result = {
                        "content": [{"type": "text", "text": self.content}],
                        "structuredContent": {"ok": self.content != "error"},
                        "isError": self.content == "error",
                    }
                else:
                    continue
                await ws.send(json.dumps({"jsonrpc": "2.0", "id": req["id"], "result": result}))
        except ConnectionClosed:
            pass

    @contextlib.asynccontextmanager
    async def connected(self, code, **kwargs):
        async with connect_tab(code, **kwargs) as ws:
            task = asyncio.create_task(self.run(ws))
            try:
                yield ws
            finally:
                self.release.set()
                await ws.close()
                await task


async def eventually(predicate, timeout=3):
    async with asyncio.timeout(timeout):
        while not predicate():
            await asyncio.sleep(0.01)


@contextlib.asynccontextmanager
async def stdio_client_for(cwd, home, executable=None, notifications=None):
    async def notify(message):
        if notifications is not None:
            notifications.append(message)

    params = StdioServerParameters(
        command=str(executable or sys.executable),
        args=[] if executable else ["-I", str(ENTRY)],
        cwd=cwd,
        env={"HOME": str(home)},
    )
    async with (
        stdio_client(params) as (reader, writer),
        ClientSession(reader, writer, message_handler=notify) as client,
    ):
        await client.initialize()
        yield client
        # Flush unsolicited tools/list_changed frames before the SDK closes its
        # receive channel. The stdio transport can otherwise write to a closed stream.
        await asyncio.wait_for(client.send_ping(), 3)
