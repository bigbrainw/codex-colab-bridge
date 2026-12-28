"""Google Colab's authenticated loopback WebSocket and per-tab MCP session."""

import asyncio
import errno
import hmac
import secrets
import socket
from contextlib import AsyncExitStack, asynccontextmanager
from datetime import timedelta
from http import HTTPStatus
from urllib.parse import parse_qs, urlsplit

import anyio
from jsonschema.validators import validator_for
from mcp import ClientSession, types
from mcp.shared.message import SessionMessage
from referencing import Registry
from websockets.asyncio.server import ServerConnection, serve
from websockets.exceptions import NegotiationError

from . import MAX_MESSAGE, NOT_PAIRED, UNKNOWN, BridgeError

ORIGINS = ("https://colab.research.google.com", "https://colab.google.com")
HANDSHAKE_SECONDS = 20
CALL_SECONDS = 50


def loopback_sockets():
    """Reserve one ephemeral port on both localhost families before serving."""
    unavailable = {errno.EAFNOSUPPORT, errno.EADDRNOTAVAIL, errno.EPROTONOSUPPORT}
    for _ in range(20):
        sockets = []
        try:
            for family, address in ((socket.AF_INET, "127.0.0.1"), (socket.AF_INET6, "::1")):
                try:
                    sock = socket.socket(family, socket.SOCK_STREAM)
                except OSError as exc:
                    if exc.errno in unavailable:
                        continue
                    raise
                sockets.append(sock)
                if family == socket.AF_INET6:
                    sock.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 1)
                try:
                    sock.bind((address, sockets[0].getsockname()[1] if len(sockets) > 1 else 0))
                except OSError as exc:
                    if exc.errno in unavailable:
                        sockets.pop().close()
                        continue
                    raise
                sock.setblocking(False)
            if not sockets:
                raise BridgeError("No loopback interface is available.")
            if sockets[0].getsockname()[1] != 3000:
                return sockets
        except OSError as exc:
            for sock in sockets:
                sock.close()
            if exc.errno != errno.EADDRINUSE:
                raise
            continue
        for sock in sockets:
            sock.close()
    raise BridgeError("Could not reserve a common loopback port.")


@asynccontextmanager
async def tab_session(ws, changes):
    """Fresh SDK streams for every accepted socket, including a reconnect."""
    inbox, incoming = anyio.create_memory_object_stream(0)
    outgoing, outbox = anyio.create_memory_object_stream(0)

    async def receive():
        async with inbox:
            async for text in ws:
                message = types.JSONRPCMessage.model_validate_json(text)
                await inbox.send(SessionMessage(message))

    async def send():
        async with outbox:
            async for message in outbox:
                await ws.send(message.message.model_dump_json(by_alias=True, exclude_none=True))

    async def on_message(message):
        # The SDK's single receiver must remain free to process tools/list replies.
        if isinstance(message, types.ServerNotification) and isinstance(
            message.root, types.ToolListChangedNotification
        ):
            changes.set()

    async with anyio.create_task_group() as group:
        group.start_soon(receive)
        group.start_soon(send)
        try:
            async with ClientSession(incoming, outgoing, message_handler=on_message) as client:
                yield client
        finally:
            group.cancel_scope.cancel()


async def discover(client):
    tools, cursors = {}, set()
    params = None
    while True:
        page = await client.list_tools(params=params)
        for tool in page.tools:
            if tool.name in tools or len(tools) >= 256:
                raise BridgeError("The notebook returned an invalid tool list.")
            tools[tool.name] = tool
        cursor = page.nextCursor
        if not cursor:
            break
        if cursor in cursors or len(cursors) >= 32:
            raise BridgeError("Colab returned an invalid tools/list cursor.")
        cursors.add(cursor)
        params = types.PaginatedRequestParams(cursor=cursor)
    if not tools:
        raise BridgeError(
            "Colab connected but advertised no notebook tools. Check the tab and reconnect."
        )
    return tools


class Frontend:
    def __init__(self):
        self._token = secrets.token_urlsafe(16)
        self.port = None
        self.addresses = []
        self.tcp_connections = 0
        self.upgrade_requests = 0
        self.websocket_upgrades = 0
        self._occupied = False
        self._client = None
        self._disconnected = None
        self.connection_id = None
        self._tools = {}
        self.ready = asyncio.Event()
        self.busy = asyncio.Lock()
        self.last_error = None
        self.tool_revision = 0
        self.on_change = None

    def _announce(self):
        self.tool_revision += 1
        if self.on_change:
            self.on_change()

    async def _follow_tools(self, changes):
        while True:
            await changes.wait()
            changes.clear()
            try:
                await self.catalog(refresh=True)
            except BridgeError:
                self.last_error = (
                    "Colab changed its tools. Check get_colab_notebook_tools(refresh=true)."
                )

    def pairing_code(self):
        return f"{self._token}&{self.port}"

    def _new_connection(self, *args, **kwargs):
        # Count accepted connections even when the peer closes before sending HTTP.
        self.tcp_connections += 1
        return ServerConnection(*args, **kwargs)

    def _authenticate(self, ws, request):
        # WebSockets checks Origin again as part of the upgrade.
        if request.headers.get_all("Origin") not in ([ORIGINS[0]], [ORIGINS[1]]):
            return ws.respond(HTTPStatus.FORBIDDEN, "Colab origin required.\n")
        try:
            query = parse_qs(urlsplit(request.path).query, keep_blank_values=True, max_num_fields=16)
            tokens = query.get("access_token", [])
            auth = request.headers.get_all("Authorization")
            if auth:
                scheme, value = auth[0].split(None, 1)
                if scheme.lower() != "bearer" or len(auth) != 1:
                    raise ValueError
                tokens.append(value)
            valid = len(tokens) == 1 and hmac.compare_digest(tokens[0], self._token)
        except (ValueError, TypeError):
            valid = False
        if not valid:
            return ws.respond(HTTPStatus.UNAUTHORIZED, "Invalid pairing code.\n")
        if self._occupied:
            return ws.respond(HTTPStatus.CONFLICT, "A notebook is already connected.\n")
        return None

    def _observe_response(self, ws, request, response):
        # A failed upgrade never reaches _handle. Keep only fixed, safe diagnostics.
        if "Upgrade" not in request.headers:
            return
        self.upgrade_requests += 1
        if self._occupied or response.status_code == HTTPStatus.SWITCHING_PROTOCOLS:
            return
        if response.status_code == HTTPStatus.FORBIDDEN:
            self.last_error = "Rejected a missing or untrusted origin. Use the Colab notebook page."
        elif response.status_code == HTTPStatus.UNAUTHORIZED:
            self.last_error = (
                "Colab sent an invalid pairing code. Open the notebook in a new tab and use "
                "this project's current code."
            )
        elif isinstance(ws.protocol.handshake_exc, NegotiationError):
            self.last_error = "WebSocket negotiation failed. Colab must offer the mcp subprotocol."
        else:
            self.last_error = f"The listener rejected a WebSocket upgrade (HTTP {response.status_code})."

    @asynccontextmanager
    async def listen(self):
        async with AsyncExitStack() as stack:
            sockets = loopback_sockets()
            for sock in sockets:
                stack.callback(sock.close)
            self.addresses = [sock.getsockname()[0] for sock in sockets]
            self.port = sockets[0].getsockname()[1]
            for sock in sockets:
                await stack.enter_async_context(
                    serve(
                        self._handle,
                        sock=sock,
                        origins=ORIGINS,
                        subprotocols=["mcp"],
                        create_connection=self._new_connection,
                        process_request=self._authenticate,
                        process_response=self._observe_response,
                        max_size=MAX_MESSAGE,
                        close_timeout=2,
                        ping_interval=20,
                        ping_timeout=60,
                    )
                )
            yield self

    async def _handle(self, ws):
        self.websocket_upgrades += 1
        # Two upgrades can be accepted before either handler gets scheduled.
        if self._occupied:
            await ws.close(code=1013, reason="Busy")
            return
        self._occupied = True
        self.last_error = None
        try:
            changes = asyncio.Event()
            async with tab_session(ws, changes) as client:
                try:
                    async with asyncio.timeout(HANDSHAKE_SECONDS):
                        await client.initialize()
                        self._tools = await discover(client)
                except TimeoutError:
                    self.last_error = (
                        "The tab opened a socket but did not finish MCP initialization. Reconnect it."
                    )
                    return
                except BridgeError as exc:
                    self.last_error = str(exc)
                    return
                self._client = client
                self._disconnected = asyncio.get_running_loop().create_future()
                self.connection_id = secrets.token_hex(8)
                self.ready.set()
                follow = asyncio.create_task(self._follow_tools(changes))
                try:
                    self._announce()
                    await ws.wait_closed()
                finally:
                    follow.cancel()
                    self.ready.clear()
                    self._disconnected.set_result(None)
                    self._disconnected = None
                    self._client = None
                    self.connection_id = None
                    self._tools = {}
                    self.last_error = "The paired tab disconnected. Reconnect it using the same code."
                    self._announce()
                    await asyncio.gather(follow, return_exceptions=True)
        except Exception:
            # Never put WebSocket URLs, raw protocol data or credentials in status.
            if not self.last_error:
                self.last_error = "Colab could not complete its MCP handshake. Reconnect the notebook."
        finally:
            self._occupied = False

    def state(self):
        if self.ready.is_set():
            return "connected"
        if self._occupied:
            return "handshaking"
        return "awaiting_pairing"

    def status(self):
        return {
            "connected": self.ready.is_set(),
            "state": self.state(),
            "listener_port": self.port,
            "tcp_connections": self.tcp_connections,
            "upgrade_requests": self.upgrade_requests,
            "websocket_upgrades": self.websocket_upgrades,
            "connection_id": self.connection_id,
            "tool_count": len(self._tools),
            "tool_revision": self.tool_revision,
            "operation_in_progress": self.busy.locked(),
            "last_error": self.last_error,
        }

    async def _while_connected(self, operation):
        # The SDK's exit can cancel its receiver before pending requests see EOF.
        # Race the operation against this specific socket, never a later session.
        task = asyncio.create_task(operation)
        try:
            await asyncio.wait((task, self._disconnected), return_when=asyncio.FIRST_COMPLETED)
            if not task.done():
                raise ConnectionError("Colab tab disconnected")
            return task.result()
        finally:
            if not task.done():
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)

    async def catalog(self, refresh=False):
        if refresh and self._client:
            client = self._client
            try:
                async with asyncio.timeout(HANDSHAKE_SECONDS):
                    tools = await self._while_connected(discover(client))
            except Exception:
                raise BridgeError(
                    "Could not refresh Colab tools. Check the notebook connection."
                ) from None
            if client is not self._client:
                raise BridgeError("The tab changed during discovery. Get the current tools again.")
            self.last_error = None
            if tools != self._tools:
                self._tools = tools
                self._announce()
        return {
            **self.status(),
            "tools": [
                tool.model_dump(mode="json", by_alias=True, exclude_none=True)
                for tool in self._tools.values()
            ],
        }

    async def call(self, connection_id, name, arguments):
        if self._client is None:
            raise BridgeError(NOT_PAIRED)
        if connection_id != self.connection_id:
            raise BridgeError(
                "The paired tab changed. Inspect get_colab_notebook_tools before calling again."
            )
        if name not in self._tools or not isinstance(arguments, dict):
            raise BridgeError(
                "Unknown notebook tool or malformed arguments. Check get_colab_notebook_tools."
            )
        if self.busy.locked():
            raise BridgeError("Another notebook operation is in progress. Nothing was sent.")
        schema = self._tools[name].inputSchema
        try:
            # Never fetch external resources when validating advertised schemas.
            validator_for(schema)(schema, registry=Registry()).validate(arguments)
        except Exception:
            raise BridgeError(
                "Arguments do not match the notebook tool schema. Nothing was sent."
            ) from None

        async with self.busy:
            try:
                result = await self._while_connected(
                    self._client.call_tool(
                        name, arguments, read_timeout_seconds=timedelta(seconds=CALL_SECONDS)
                    )
                )
                return result.model_dump(mode="json", by_alias=True, exclude_none=True)
            except Exception:
                raise BridgeError(UNKNOWN) from None
