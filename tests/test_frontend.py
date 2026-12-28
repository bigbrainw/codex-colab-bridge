import asyncio
import contextlib
import json
import logging
import unittest
from unittest.mock import patch

from websockets.exceptions import InvalidStatus

from colab_bridge import BridgeError
from colab_bridge.frontend import ORIGINS, Frontend
from tests.fixtures import GET, Notebook, connect_tab, eventually


class TestColab(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.stack = contextlib.AsyncExitStack()
        self.addAsyncCleanup(self.stack.aclose)
        self.tab = await self.stack.enter_async_context(Frontend().listen())
        self.code = self.tab.pairing_code()
        self.stack.enter_context(patch.object(logging.getLogger("websockets.server"), "disabled", True))

    async def ready(self):
        await asyncio.wait_for(self.tab.ready.wait(), 2)

    def assert_attempts(self, tcp, requests, upgrades):
        status = self.tab.status()
        self.assertEqual(status["listener_port"], self.tab.port)
        self.assertEqual(status["tcp_connections"], tcp)
        self.assertEqual(status["upgrade_requests"], requests)
        self.assertEqual(status["websocket_upgrades"], upgrades)
        self.assertNotIn(self.code.split("&")[0], json.dumps(status))

    async def test_incomplete_tcp_and_colab_startup_are_distinguishable(self):
        self.assert_attempts(0, 0, 0)
        _, writer = await asyncio.open_connection("127.0.0.1", self.tab.port)
        writer.close()
        await writer.wait_closed()
        await eventually(lambda: self.tab.status()["tcp_connections"] == 1)
        self.assert_attempts(1, 0, 0)
        self.assertEqual(self.tab.state(), "awaiting_pairing")

        # Colab sends this notification on WebSocket open and currently negotiates
        # the June 2025 revision when a newer client requests initialization.
        async with connect_tab(self.code, host="localhost") as ws:
            await ws.send(json.dumps({"jsonrpc": "2.0", "method": "notifications/tools/list_changed"}))
            init = json.loads(await asyncio.wait_for(ws.recv(), 2))
            self.assertEqual(init["method"], "initialize")
            self.assertEqual(self.tab.state(), "handshaking")
            self.assert_attempts(2, 1, 1)
            result = {
                "protocolVersion": "2025-06-18",
                "capabilities": {"tools": {"listChanged": True}},
                "serverInfo": {"name": "ColabMCP", "version": "1.0.0"},
            }
            await ws.send(json.dumps({"jsonrpc": "2.0", "id": init["id"], "result": result}))
            notebook = Notebook(tools=[GET])
            task = asyncio.create_task(notebook.run(ws))
            try:
                await self.ready()
                self.assert_attempts(2, 1, 1)
                self.assertIsNone(self.tab.last_error)
                self.assertEqual(self.tab.status()["tool_count"], 1)
                self.assertFalse(notebook.calls)
            finally:
                await ws.close()
                await task
        await eventually(lambda: self.tab.state() == "awaiting_pairing")
        self.assert_attempts(2, 1, 1)

    async def test_same_port_and_fresh_session_for_each_family(self):
        self.assertIn("127.0.0.1", self.tab.addresses)
        self.assertNotEqual(self.tab.port, 3000)
        previous = None
        for addr in self.tab.addresses:
            host = "[::1]" if addr == "::1" else addr
            notebook = Notebook()
            async with notebook.connected(
                self.code, host=host, origin=ORIGINS[1], bearer=host == "[::1]"
            ):
                await self.ready()
                self.assertNotEqual(previous, self.tab.connection_id)
                previous = self.tab.connection_id
                self.assertEqual(
                    notebook.messages[:4],
                    ["initialize", "notifications/initialized", "tools/list", "tools/list"],
                )
                self.assertEqual(self.tab.status()["tool_count"], 2)
                result = await self.tab.call(previous, "get_cells", {"index": 0})
                self.assertEqual(result["content"][0]["text"], "fixture")
                self.assertEqual(len(notebook.calls), 1)
            await eventually(lambda: self.tab.state() == "awaiting_pairing")
            self.assertFalse(self.tab.status()["connected"])

    async def test_reject_bad_token_origin_and_protocol(self):
        token, port = self.code.split("&")
        for code, kwargs, status, reason in (
            (f"{token}extra&{port}", {}, 401, "invalid pairing code"),
            (self.code, {"origin": f"https://{token}.example.com"}, 403, "origin"),
            (self.code, {"origin": None}, 403, "origin"),
            (self.code, {"protocol": f"unrelated-{token}"}, 400, "subprotocol"),
        ):
            with self.assertRaises(InvalidStatus) as err:
                async with connect_tab(code, **kwargs):
                    self.fail("Unexpected connection")
            self.assertEqual(err.exception.response.status_code, status)
            self.assertIn(reason, self.tab.last_error)
            self.assertNotIn(token, json.dumps(self.tab.status()))
        self.assertFalse(self.tab.ready.is_set())
        self.assert_attempts(4, 4, 0)
        async with Notebook().connected(self.code):
            await self.ready()
            self.assert_attempts(5, 5, 1)
            self.assertIsNone(self.tab.last_error)

    async def test_busy_reject_does_not_interrupt_client(self):
        async with Notebook().connected(self.code):
            await self.ready()
            with self.assertRaises(InvalidStatus) as err:
                async with connect_tab(self.code):
                    self.fail("Second tab must not replace the first")
            self.assertEqual(err.exception.response.status_code, 409)
            self.assert_attempts(2, 2, 1)
            self.assertIsNone(self.tab.last_error)
            self.assertTrue(self.tab.ready.is_set())
            await self.tab.call(self.tab.connection_id, "get_cells", {})

    async def test_socket_alone_never_counts_as_connected_or_kills_retries(self):
        with patch("colab_bridge.frontend.HANDSHAKE_SECONDS", 0.1):
            async with connect_tab(self.code) as ws:
                self.assertEqual(json.loads(await ws.recv())["method"], "initialize")
                self.assertEqual(self.tab.state(), "handshaking")
                await asyncio.wait_for(ws.wait_closed(), 2)
        await eventually(lambda: self.tab.state() == "awaiting_pairing")
        self.assertIn("initialization", self.tab.last_error)
        async with Notebook().connected(self.code):
            await self.ready()

    async def test_no_tools_failure_and_recovery(self):
        async with Notebook(tools=[]).connected(self.code) as ws:
            await asyncio.wait_for(ws.wait_closed(), 2)
        await eventually(lambda: self.tab.state() == "awaiting_pairing")
        self.assertIn("no notebook tools", self.tab.last_error)
        async with Notebook().connected(self.code):
            await self.ready()

    async def test_reconnect_cannot_run_a_stale_or_invalid_request(self):
        async with Notebook().connected(self.code):
            await self.ready()
            old = self.tab.connection_id
        await eventually(lambda: self.tab.state() == "awaiting_pairing")
        notebook = Notebook()
        async with notebook.connected(self.code):
            await self.ready()
            for cid, name, args in [
                (old, "run_code_cell", {"index": 0}),
                (self.tab.connection_id, "run_code_cell", {}),
                (self.tab.connection_id, "unknown", {}),
                (self.tab.connection_id, "get_cells", {"index": "wrong"}),
            ]:
                with self.assertRaises(BridgeError):
                    await self.tab.call(cid, name, args)
            self.assertFalse(notebook.calls)

    async def test_dropped_operation_fails_closed_without_replay(self):
        notebook = Notebook(hold=True)
        async with notebook.connected(self.code) as ws:
            await self.ready()
            call = asyncio.create_task(
                self.tab.call(self.tab.connection_id, "run_code_cell", {"index": 1})
            )
            await asyncio.wait_for(notebook.called.wait(), 2)
            with self.assertRaisesRegex(BridgeError, "in progress"):
                await self.tab.call(self.tab.connection_id, "get_cells", {})
            await ws.close()
            with self.assertRaisesRegex(BridgeError, "unknown"):
                await asyncio.wait_for(call, 3)
        self.assertEqual(len(notebook.calls), 1)
        await eventually(lambda: self.tab.state() == "awaiting_pairing")
        second = Notebook()
        async with second.connected(self.code):
            await self.ready()
            self.assertFalse(second.calls)

    async def test_large_outputs_and_error_results(self):
        notebook = Notebook(content="x" * (1024 * 1024 + 4096))
        async with notebook.connected(self.code):
            await self.ready()
            r = await self.tab.call(self.tab.connection_id, "get_cells", {})
            self.assertEqual(r["content"][0]["text"], notebook.content)
            notebook.content = "error"
            r = await self.tab.call(self.tab.connection_id, "get_cells", {})
            self.assertTrue(r["isError"])
            self.assertFalse(r["structuredContent"]["ok"])

    async def test_discovery_refresh_and_schema_resolution(self):
        notebook = Notebook(tools=[GET])
        async with notebook.connected(self.code):
            await self.ready()
            notebook.tools = [
                {
                    "name": "new_tool",
                    "inputSchema": {"type": "object", "$ref": "https://example.invalid/schema"},
                }
            ]
            result = await self.tab.catalog(refresh=True)
            self.assertEqual(result["tools"][0]["name"], "new_tool")
            with self.assertRaisesRegex(BridgeError, "Nothing was sent"):
                await self.tab.call(self.tab.connection_id, "new_tool", {})
            self.assertFalse(notebook.calls)
