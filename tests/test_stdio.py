import asyncio
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

from mcp.shared.memory import create_connected_server_and_client_session

from colab_bridge import BridgeError
from colab_bridge.cli import doctor
from colab_bridge.local import ENTRY, Workspace, prepare
from colab_bridge.server import CALL, LOCAL, OPEN, STATUS, TOOLS, make_server
from tests.fixtures import Notebook, eventually, stdio_client_for


class TestStdio(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        # A short mock home keeps even macOS's 104-byte socket limit isolated.
        self.temp = tempfile.TemporaryDirectory(dir="/tmp")
        self.addCleanup(self.temp.cleanup)
        self.home = Path(self.temp.name).resolve()
        self.base = self.home / ".local/state/colab-mcp-bridge"
        self.cwd = self.home / "project with spaces"
        self.cwd.mkdir()
        self.project = Workspace(self.cwd, self.base)
        self.addAsyncCleanup(self.stop_project, self.project)

    async def stop_project(self, project):
        await project.request("stop")
        await eventually(lambda: not project.sock.exists())

    def client(self, **kwargs):
        return stdio_client_for(self.cwd, self.home, **kwargs)

    async def start(self, client):
        started = await client.call_tool(OPEN, {"copy_to_clipboard": False})
        self.assertFalse(started.isError, started.content)
        self.assertEqual(started.structuredContent["state"], "awaiting_pairing")
        self.assertIn("Connect to a local Colab MCP server", started.content[0].text)
        self.assertEqual(started.content[0].text, started.structuredContent["instructions"])
        self.assertFalse(started.structuredContent["result"])
        self.assertFalse(started.structuredContent["copied"])
        code = (await self.project.request("pair"))["pairing_code"]
        self.assertNotIn(code.split("&")[0], started.model_dump_json())
        return code

    async def test_cached_tools_after_late_pairing_notifications_and_restart(self):
        notices = []
        async with self.client(notifications=notices) as client:
            before = await client.list_tools()
            self.assertEqual({t.name for t in before.tools}, set(LOCAL))
            self.assertFalse(self.project.sock.exists())
            initial = await client.call_tool(STATUS)
            self.assertEqual(initial.structuredContent["state"], "not_started")
            self.assertTrue((await client.call_tool(TOOLS)).isError)
            code = await self.start(client)
            timeout = await client.call_tool(STATUS, {"wait_seconds": 1})
            self.assertFalse(timeout.structuredContent["connected"])
            self.assertEqual(await self.start(client), code)
        # The first client has exited. The same credentials must still work.
        notebook = Notebook()
        async with self.client(notifications=notices) as client:
            self.assertNotIn("get_cells", [t.name for t in (await client.list_tools()).tools])
            async with notebook.connected(code):
                status = await client.call_tool(STATUS, {"wait_seconds": 3})
                self.assertTrue(status.structuredContent["connected"])
                self.assertEqual(status.structuredContent["tool_count"], 2)
                self.assertTrue(any("notifications/tools/list_changed" in str(m) for m in notices))
                catalog = (await client.call_tool(TOOLS)).structuredContent
                self.assertEqual([t["name"] for t in catalog["tools"]], ["get_cells", "run_code_cell"])
                params = {
                    "connection_id": catalog["connection_id"],
                    "tool_name": "get_cells",
                    "arguments": {},
                }
                result = await client.call_tool(CALL, params)
                self.assertFalse(result.isError)
                self.assertEqual(result.content[0].text, "fixture")
                self.assertEqual(result.structuredContent, {"ok": True})
                self.assertIn("get_cells", [t.name for t in (await client.list_tools()).tools])
                self.assertFalse((await client.call_tool("get_cells", {"index": 2})).isError)
                already = await client.call_tool(OPEN)
                self.assertTrue(already.structuredContent["result"])
                self.assertFalse(already.structuredContent["copied"])
                async with self.client() as fresh:
                    self.assertIn("get_cells", [t.name for t in (await fresh.list_tools()).tools])
                    self.assertTrue((await fresh.call_tool(STATUS)).structuredContent["connected"])
                self.assertEqual(len(notebook.calls), 2)
            async with asyncio.timeout(3):
                while (await self.project.request("status"))["state"] != "awaiting_pairing":
                    await asyncio.sleep(0.01)
            async with Notebook().connected(code):
                await client.call_tool(STATUS, {"wait_seconds": 3})
                stale = await client.call_tool(CALL, params)
                self.assertTrue(stale.isError)
                self.assertIn("changed", stale.content[0].text)
                self.assertTrue((await client.call_tool("get_cells", {})).isError)
            await eventually(
                lambda: sum("notifications/tools/list_changed" in str(m) for m in notices) >= 4
            )

    async def test_session_opened_before_listener_sees_pairing_and_restart(self):
        notices = []

        async def wait_for_changes(expected):
            await eventually(
                lambda: sum("notifications/tools/list_changed" in str(m) for m in notices) == expected,
                timeout=5,
            )

        async with self.client(notifications=notices) as peer, self.client() as owner:
            self.assertEqual({t.name for t in (await peer.list_tools()).tools}, set(LOCAL))
            self.assertFalse(self.project.directory.exists())
            for attempt in range(2):
                code = await self.start(owner)
                async with Notebook().connected(code):
                    # The peer has made no requests since before this listener existed.
                    await wait_for_changes(2 * attempt + 1)
                    self.assertIn("get_cells", {t.name for t in (await peer.list_tools()).tools})
                    await self.stop_project(self.project)
                    await wait_for_changes(2 * attempt + 2)

    async def test_passive_clients_see_connect_tools_changed_and_disconnect(self):
        first, second = [], []

        def count(messages):
            return sum("notifications/tools/list_changed" in str(m) for m in messages)

        async def both_received(n):
            await eventually(lambda: count(first) >= n and count(second) >= n)
            self.assertEqual((count(first), count(second)), (n, n))

        async with self.client(notifications=first) as agent:
            code = await self.start(agent)
            async with self.client(notifications=second) as peer:
                self.assertEqual({t.name for t in (await peer.list_tools()).tools}, set(LOCAL))
                notebook = Notebook()
                async with notebook.connected(code) as ws:
                    # No status call or polling triggers these client notifications.
                    await both_received(1)
                    self.assertIn("run_code_cell", {t.name for t in (await peer.list_tools()).tools})
                    notebook.tools = notebook.tools[:1]
                    await ws.send(
                        json.dumps({"jsonrpc": "2.0", "method": "notifications/tools/list_changed"})
                    )
                    await both_received(2)
                    self.assertNotIn("run_code_cell", {t.name for t in (await agent.list_tools()).tools})
                    self.assertFalse(notebook.calls)
                await both_received(3)
                self.assertEqual({t.name for t in (await agent.list_tools()).tools}, set(LOCAL))

    async def test_clipboard_opt_out_and_pairing_privacy(self):
        async with self.client() as client:
            code = await self.start(client)
            with patch("colab_bridge.local.copy_code") as copy:
                no_copy = await prepare(self.project, False)
                copy.assert_not_called()
                copied = await prepare(self.project, True)
                copy.assert_called_once_with(code)
                self.assertTrue(copied["copied"])
                self.assertFalse(no_copy["copied"])
            self.assertNotIn(code.split("&")[0], json.dumps(copied))
            self.assertEqual(self.project.directory.stat().st_mode & 0o777, 0o700)
            self.assertEqual(self.project.sock.stat().st_mode & 0o777, 0o600)
            self.assertEqual(
                [p.name for p in self.project.directory.iterdir() if p.is_file()], ["owner.lock"]
            )
            self.assertEqual((self.project.directory / "owner.lock").stat().st_size, 0)

    async def test_redacted_diagnostics_exclude_machine_and_connection_details(self):
        self.assertEqual((await doctor(self.project, redact=True))["status"]["state"], "not_started")
        self.assertFalse(self.project.sock.exists())
        async with self.client() as client:
            code = await self.start(client)
            async with Notebook().connected(code):
                state = await self.project.request("status", wait_seconds=3)
                self.assertTrue(state["connected"])
                private = await doctor(self.project)
                public = await doctor(self.project, redact=True)
                self.assertEqual(private["status"]["workspace"], str(self.cwd))
                self.assertEqual(public["status"]["websocket_upgrades"], 1)
                for field in ("workspace", "listener_port", "connection_id", "last_error"):
                    self.assertNotIn(field, public["status"])
                for secret in (
                    str(self.home),
                    sys.executable,
                    state["connection_id"],
                    code.split("&")[0],
                ):
                    self.assertNotIn(secret, json.dumps(public))

    async def test_read_only_token_recovery_is_available_before_and_after_a_wait(self):
        async with self.client() as client:
            opened = await client.call_tool(OPEN, {"copy_to_clipboard": False})
            pending = await client.call_tool(STATUS, {"wait_seconds": 1})
            self.assertEqual(pending.structuredContent["state"], "awaiting_pairing")
            token = (await self.project.request("pair"))["pairing_code"].split("&")[0]
            for message in (opened.content[0].text, pending.structuredContent["next_step"]):
                self.assertIn("read-only", message)
                self.assertIn("Connect separate tabs", message)
                self.assertIn("new tab (⌘T)", message)
                self.assertIn("without the #", message)
                self.assertIn("Duplicate Tab", message)
                self.assertNotIn(token, message)

    async def test_pending_code_reuse_is_shared_and_resets_with_listener(self):
        async with self.client() as a, self.client() as b:
            first, second = await asyncio.gather(
                a.call_tool(OPEN, {"copy_to_clipboard": False}),
                b.call_tool(OPEN, {"copy_to_clipboard": False}),
            )
            responses = (first.structuredContent, second.structuredContent)
            self.assertCountEqual([r["pairing_reused"] for r in responses], [False, True])
            self.assertEqual(
                first.structuredContent["listener_port"], second.structuredContent["listener_port"]
            )
            reused = next(r for r in responses if r["pairing_reused"])
            self.assertIn("same pending code", reused["instructions"])
            self.assertIn(str(reused["listener_port"]), reused["instructions"])
            status = (await b.call_tool(STATUS)).structuredContent
            self.assertIn("No connection has reached", status["next_step"])
            self.assertIn(str(status["listener_port"]), status["next_step"])
            self.assertIn("read-only field copies", status["next_step"])
            self.assertNotIn("paste the code", status["next_step"])
            await self.stop_project(self.project)
            new = await a.call_tool(OPEN, {"copy_to_clipboard": False})
            self.assertFalse(new.structuredContent["pairing_reused"])

    async def test_legacy_pending_listener_reports_neither_new_nor_reused(self):
        listener = AsyncMock()
        listener.request.return_value = {
            "state": "awaiting_pairing",
            "connected": False,
            "version": "1.2.0",
            "listener_port": 53123,
            "pairing_code": "private-example&53123",
        }
        with patch("colab_bridge.local.copy_code") as copy:
            result = await prepare(listener, True)
            copy.assert_called_once_with("private-example&53123")
        self.assertNotIn("private-example", json.dumps(result))
        self.assertNotIn("pairing_reused", result)
        self.assertNotIn("fresh", result["instructions"].lower())
        self.assertIn("53123", result["instructions"])

    async def test_status_distinguishes_tcp_probe_from_unreached_listener(self):
        async with self.client() as client:
            await self.start(client)
            state = await self.project.request("status")
            _, writer = await asyncio.open_connection("127.0.0.1", state["listener_port"])
            writer.close()
            await writer.wait_closed()
            async with asyncio.timeout(3):
                while True:
                    status = (await client.call_tool(STATUS)).structuredContent
                    if status["tcp_connections"]:
                        break
                    await asyncio.sleep(0.01)
            self.assertIn("no WebSocket upgrade", status["next_step"])
            self.assertNotIn("No connection has reached", status["next_step"])

    async def test_default_agent_request_private_copy_and_copy_failure_recovery(self):
        async with self.client() as client:
            code = await self.start(client)
        async with create_connected_server_and_client_session(make_server(self.project)) as agent:
            with patch("colab_bridge.local.subprocess.run") as clipboard:
                result = await agent.call_tool(OPEN)
                self.assertFalse(result.isError)
                self.assertTrue(result.structuredContent["copied"])
                self.assertIn("paste the code", result.content[0].text)
                self.assertNotIn(code.split("&")[0], result.model_dump_json())
                self.assertEqual(clipboard.call_args.args, (["/usr/bin/pbcopy"],))
                self.assertEqual(clipboard.call_args.kwargs["input"], code.encode("ascii"))
                clipboard.side_effect = OSError("clipboard unavailable")
                failed = await agent.call_tool(OPEN)
                self.assertTrue(failed.isError)
                self.assertIn("pair --copy", failed.content[0].text)
                self.assertNotIn(code.split("&")[0], failed.model_dump_json())
            self.assertEqual((await self.project.request("pair"))["pairing_code"], code)
            async with Notebook().connected(code):
                checked = await agent.call_tool(STATUS, {"wait_seconds": 3})
                self.assertTrue(checked.structuredContent["connected"])

    async def test_service_restart_removes_stale_tools_and_replaces_pairing(self):
        notices = []

        def count():
            return sum("notifications/tools/list_changed" in str(m) for m in notices)

        async with self.client(notifications=notices) as agent:
            first = await self.start(agent)
            async with Notebook().connected(first):
                await eventually(lambda: count() >= 1)
                self.assertIn("get_cells", {t.name for t in (await agent.list_tools()).tools})
                await self.stop_project(self.project)
                await eventually(lambda: count() >= 2)
                self.assertEqual({t.name for t in (await agent.list_tools()).tools}, set(LOCAL))
            second = await self.start(agent)
            self.assertNotEqual(first, second)
            async with Notebook().connected(second):
                await eventually(lambda: count() >= 3)
                self.assertIn("get_cells", {t.name for t in (await agent.list_tools()).tools})
            await eventually(lambda: count() >= 4)

    async def test_discovery_is_lazy_invalid_calls_are_safe(self):
        async with self.client() as client:
            await client.list_tools()
            for name, args in [
                (OPEN, {"copy_to_clipboard": 123}),
                (STATUS, {"wait_seconds": 1000}),
                (CALL, {}),
                ("run_code_cell", {"index": 1}),
                (TOOLS, {"unknown": 5}),
            ]:
                self.assertTrue((await client.call_tool(name, args)).isError)
            self.assertFalse(self.project.directory.exists())

    async def test_concurrent_pair_clients_and_workspace_isolation(self):
        async with self.client() as a, self.client() as b:
            codes = await asyncio.gather(self.start(a), self.start(b))
            self.assertEqual(codes[0], codes[1])
            other = self.cwd / "other"
            other.mkdir()
            project = Workspace(other, self.base)
            self.addAsyncCleanup(self.stop_project, project)
            async with Notebook().connected(codes[0]):
                self.assertTrue(
                    (await a.call_tool(STATUS, {"wait_seconds": 2})).structuredContent["connected"]
                )
                self.assertTrue((await b.call_tool(STATUS)).structuredContent["connected"])
                async with stdio_client_for(other, self.home) as c:
                    self.assertFalse((await c.call_tool(STATUS)).structuredContent["connected"])
                    await c.call_tool(OPEN, {"copy_to_clipboard": False})
                    other_code = (await project.request("pair"))["pairing_code"]
                    self.assertNotEqual(codes[0], other_code)
                    self.assertFalse((await c.call_tool(STATUS)).structuredContent["connected"])
                    self.assertTrue((await a.call_tool(STATUS)).structuredContent["connected"])

    async def test_mcp_cancelled_wait_preserves_listener(self):
        async with self.client() as client:
            code = await self.start(client)
            with self.assertRaises(TimeoutError):
                async with asyncio.timeout(0.1):
                    await client.call_tool(STATUS, {"wait_seconds": 30})
            async with Notebook().connected(code):
                result = await client.call_tool(STATUS, {"wait_seconds": 2})
                self.assertTrue(result.structuredContent["connected"])

    async def test_insecure_directory_refused(self):
        self.base.mkdir(parents=True, mode=0o755)
        self.base.chmod(0o755)
        try:
            with self.assertRaisesRegex(BridgeError, "private directory"):
                await self.project.request("status")
        finally:
            self.base.chmod(0o700)

    async def test_stalled_workspace_does_not_hide_startup_tools(self):
        self.project.check(create=True)

        async def hang(reader, writer):
            try:
                await reader.read()
            finally:
                writer.close()

        async with (
            await asyncio.start_unix_server(hang, path=self.project.sock),
            self.client() as client,
            asyncio.timeout(5),
        ):
            self.assertEqual({t.name for t in (await client.list_tools()).tools}, set(LOCAL))
            result = await client.call_tool(STATUS)
            self.assertTrue(result.isError)
            self.assertIn("stopped responding", result.content[0].text)

    async def test_stop_refused_during_operation_and_workspace_control_mismatch(self):
        async with self.client() as client:
            code = await self.start(client)
            notebook = Notebook(hold=True)
            async with notebook.connected(code):
                status = await client.call_tool(STATUS, {"wait_seconds": 3})
                params = {
                    "connection_id": status.structuredContent["connection_id"],
                    "tool_name": "get_cells",
                    "arguments": {},
                }
                operation = asyncio.create_task(client.call_tool(CALL, params))
                try:
                    await asyncio.wait_for(notebook.called.wait(), 3)
                    with self.assertRaisesRegex(BridgeError, "in progress"):
                        await self.project.request("stop")
                    with self.assertRaisesRegex(BridgeError, "Mismatched"):
                        await self.project.request("pair", workspace="unrelated")
                finally:
                    notebook.release.set()
                    completed = await operation
                self.assertFalse(completed.isError)

    async def test_codex_style_discovery_fallback(self):
        p = await asyncio.create_subprocess_exec(
            sys.executable,
            "-I",
            str(ENTRY),
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            cwd=self.cwd,
            env={**os.environ, "HOME": str(self.home)},
        )

        async def exchange(req):
            p.stdin.write(json.dumps({"jsonrpc": "2.0", **req}).encode() + b"\n")
            await p.stdin.drain()
            if "id" in req:
                return json.loads(await asyncio.wait_for(p.stdout.readline(), 5))

        try:
            discovery = await exchange({"id": 1, "method": "server/discover", "params": {}})
            self.assertIn("error", discovery)
            init = await exchange(
                {
                    "id": 2,
                    "method": "initialize",
                    "params": {
                        "protocolVersion": "2025-11-25",
                        "capabilities": {},
                        "clientInfo": {"name": "codex", "version": "0.180.0"},
                    },
                }
            )
            self.assertTrue(init["result"]["capabilities"]["tools"]["listChanged"])
            await exchange({"method": "notifications/initialized"})
            listed = await exchange({"id": 3, "method": "tools/list", "params": {}})
            self.assertEqual({t["name"] for t in listed["result"]["tools"]}, set(LOCAL))
        finally:
            p.stdin.close()
            await asyncio.wait_for(p.wait(), 4)
        self.assertEqual(p.returncode, 0)
        self.assertEqual(await p.stderr.read(), b"")
