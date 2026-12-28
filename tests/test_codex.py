"""Installed command and optional real Codex discovery, without starting a model."""

import asyncio
import json
import os
import shutil
import tempfile
import unittest
from pathlib import Path

from colab_bridge import VERSION
from colab_bridge.local import Workspace
from colab_bridge.server import CALL, LOCAL, OPEN, STATUS, TOOLS
from tests.fixtures import Notebook, eventually, stdio_client_for

OVERRIDE = os.environ.get("COLAB_BRIDGE_TEST_COMMAND")
COMMAND = Path(OVERRIDE) if OVERRIDE else Path.home() / ".local/bin/colab-mcp"
CODEX = shutil.which("codex")


async def codex_discovery(home):
    # Only the single installed command is registered in this disposable Codex home.
    (home / "config.toml").write_text(
        "[mcp_servers.colab-mcp]\ncommand = " + json.dumps(str(COMMAND)) + "\n"
    )
    proc = await asyncio.create_subprocess_exec(
        CODEX,
        "app-server",
        "--stdio",
        cwd=home,
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
        env={
            "PATH": os.environ["PATH"],
            "HOME": str(home),
            "CODEX_HOME": str(home),
            "TMPDIR": str(home),
        },
    )

    async def send(method, params, request_id=None):
        message = {"method": method, "params": params}
        if request_id is not None:
            message["id"] = request_id
        proc.stdin.write(json.dumps(message).encode() + b"\n")
        await proc.stdin.drain()
        if request_id is None:
            return None
        async with asyncio.timeout(15):
            while True:
                line = await proc.stdout.readline()
                if not line:
                    raise RuntimeError("Codex stopped before discovery")
                response = json.loads(line)
                if response.get("id") == request_id:
                    return response["result"]

    try:
        await send(
            "initialize",
            {
                "clientInfo": {"name": "colab_mcp_test", "version": "1.0.0"},
                "capabilities": {"experimentalApi": True},
            },
            1,
        )
        await send("initialized", {})
        result = await send(
            "mcpServerStatus/list", {"serverName": "colab-mcp", "detail": "toolsAndAuthOnly"}, 2
        )
        return set(next(r["tools"] for r in result["data"] if r["name"] == "colab-mcp"))
    finally:
        proc.stdin.close()
        try:
            await asyncio.wait_for(proc.wait(), 3)
        except TimeoutError:
            proc.terminate()
            await proc.wait()


@unittest.skipUnless(
    OVERRIDE or (COMMAND.is_file() and "codex-colab-bridge" in COMMAND.resolve().parts),
    "Set COLAB_BRIDGE_TEST_COMMAND to the installed bridge executable",
)
class TestCodex(unittest.IsolatedAsyncioTestCase):
    async def test_installed_mcp_from_outside_checkout(self):
        with tempfile.TemporaryDirectory(dir="/tmp") as temp:
            home = Path(temp).resolve()
            project = Workspace(home, home / ".local/state/colab-mcp-bridge")
            # The detached listener must come from the installed package alone.
            (home / "run.py").write_text("raise RuntimeError('unexpected workspace script')")
            (home / "colab_bridge.py").write_text("raise RuntimeError('unexpected workspace import')")
            try:
                async with stdio_client_for(home, home, executable=COMMAND) as client:
                    self.assertEqual({t.name for t in (await client.list_tools()).tools}, set(LOCAL))
                    self.assertFalse(project.sock.exists())
                    start = await client.call_tool(OPEN, {"copy_to_clipboard": False})
                    self.assertFalse(start.isError, start.content)
                    self.assertEqual(start.structuredContent["version"], VERSION)
                    self.assertEqual(start.structuredContent["state"], "awaiting_pairing")
                    code = (await project.request("pair"))["pairing_code"]
                    async with Notebook().connected(code):
                        status = await client.call_tool(STATUS, {"wait_seconds": 3})
                        self.assertTrue(status.structuredContent["connected"])
                        tools = (await client.call_tool(TOOLS)).structuredContent
                        result = await client.call_tool(
                            CALL,
                            {
                                "connection_id": tools["connection_id"],
                                "tool_name": "get_cells",
                                "arguments": {},
                            },
                        )
                        self.assertEqual(result.content[0].text, "fixture")
                        self.assertEqual(
                            {t.name for t in (await client.list_tools()).tools},
                            set(LOCAL) | {"get_cells", "run_code_cell"},
                        )
            finally:
                await project.request("stop")
                await eventually(lambda: not project.sock.exists())

    @unittest.skipUnless(CODEX, "Requires the Codex CLI")
    async def test_real_codex_discovery(self):
        with tempfile.TemporaryDirectory(dir="/tmp") as temp:
            home = Path(temp).resolve()
            project = Workspace(home, home / ".local/state/colab-mcp-bridge")
            self.assertEqual(await codex_discovery(home), set(LOCAL))
            self.assertFalse(project.sock.exists())
            try:
                async with stdio_client_for(home, home, executable=COMMAND) as client:
                    await client.call_tool(OPEN, {"copy_to_clipboard": False})
                    code = (await project.request("pair"))["pairing_code"]
                    async with Notebook().connected(code):
                        status = await client.call_tool(STATUS, {"wait_seconds": 3})
                        self.assertTrue(status.structuredContent["connected"])
                        self.assertEqual(
                            await codex_discovery(home), set(LOCAL) | {"get_cells", "run_code_cell"}
                        )
            finally:
                await project.request("stop")
                await eventually(lambda: not project.sock.exists())
