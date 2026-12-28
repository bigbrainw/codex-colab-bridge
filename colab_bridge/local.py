"""Private per-workspace IPC. No service starts on ordinary MCP discovery."""

import asyncio
import contextlib
import fcntl
import hashlib
import json
import logging
import os
import signal
import stat
import subprocess
import sys
import threading
import time
from pathlib import Path

from . import FRESH_TAB_HELP, MAX_MESSAGE, NOT_PAIRED, PAIR_HELP, UNKNOWN, VERSION, BridgeError

BASE = Path.home() / ".local/state/colab-mcp-bridge"
# Resolve beside this module so detached listeners work in both a wheel and a checkout.
ENTRY = Path(__file__).resolve().with_name("__main__.py")
IDLE_SECONDS = 30 * 60
PAIRED_IDLE_SECONDS = 8 * 60 * 60
WIRE_LIMIT = 2 * MAX_MESSAGE + 1024
DISCOVERY_SECONDS = 2


def private_dir(path, create):
    if create:
        path.mkdir(mode=0o700, parents=True, exist_ok=True)
    try:
        st = path.lstat()
    except FileNotFoundError:
        return False
    if not stat.S_ISDIR(st.st_mode) or st.st_uid != os.getuid() or st.st_mode & 0o077:
        raise BridgeError("Colab state must be a private directory owned by this user (0700).")
    return True


def encode(value):
    raw = json.dumps(value, separators=(",", ":"), ensure_ascii=False, allow_nan=False).encode() + b"\n"
    if len(raw) > WIRE_LIMIT:
        raise BridgeError("Colab message too large. Request fewer cells or omit their outputs.")
    return raw


class Workspace:
    def __init__(self, path, base=BASE):
        self.path = Path(path).resolve(strict=True)
        if not self.path.is_dir():
            raise BridgeError("Choose a directory for the Colab workspace.")
        key = hashlib.sha256(os.fsencode(self.path)).hexdigest()[:24]
        self.directory = base / key
        self.sock = self.directory / "bridge.sock"
        if len(os.fsencode(self.sock)) >= 104:
            raise BridgeError("The Colab state directory is too long for a Unix socket.")

    def check(self, create=False):
        return private_dir(self.directory.parent, create) and private_dir(self.directory, create)

    def offline(self):
        return {
            "workspace": str(self.path),
            "version": VERSION,
            "state": "not_started",
            "connected": False,
            "connection_id": None,
            "tool_count": 0,
            "operation_in_progress": False,
            "last_error": None,
        }

    async def _connect(self):
        if not self.check():
            return None
        try:
            async with asyncio.timeout(DISCOVERY_SECONDS):
                return await asyncio.open_unix_connection(self.sock, limit=WIRE_LIMIT)
        except (FileNotFoundError, ConnectionRefusedError):
            return None
        except TimeoutError:
            raise BridgeError(
                "The workspace's Colab listener did not respond. Check colab-mcp status."
            ) from None

    async def changes(self):
        """Read only catalog revisions, without keeping an idle service alive."""
        streams = await self._connect()
        if not streams:
            return
        reader, writer = streams
        try:
            writer.write(encode({"workspace": str(self.path), "action": "watch"}))
            await writer.drain()
            while raw := await reader.readline():
                message = json.loads(raw)
                if "tool_revision" not in message:
                    return
                yield message
        finally:
            writer.close()
            with contextlib.suppress(OSError):
                await writer.wait_closed()

    def _launch(self):
        # Only an explicit connect request gets a detached, idle-expiring service.
        self.check(create=True)
        child = subprocess.Popen(
            [sys.executable, "-I", str(ENTRY), "--workspace", str(self.path), "_serve"],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
            close_fds=True,
            cwd=Path.home(),
            env={
                key: os.environ[key] for key in ("HOME", "TMPDIR", "LANG", "PATH") if key in os.environ
            },
        )
        threading.Thread(target=child.wait, daemon=True).start()

    async def request(self, action, **params):
        streams = await self._connect()
        if streams is None and action == "pair":
            self._launch()
            deadline = time.monotonic() + 8
            while time.monotonic() < deadline:
                await asyncio.sleep(0.05)
                streams = await self._connect()
                if streams:
                    break
            if streams is None:
                raise BridgeError(
                    "Colab bridge did not start. Run colab-mcp doctor from this directory."
                )
        if streams is None:
            if action == "call":
                raise BridgeError(
                    "The previous connection is gone. No call was sent. Pair the notebook again."
                )
            return self.offline()
        reader, writer = streams
        # Listing the local tools must fit within Codex's server startup budget
        # even when an old workspace service is unresponsive.
        seconds = DISCOVERY_SECONDS
        if action == "call":
            seconds = 56
        elif action == "tools" and params.get("refresh"):
            seconds = 25
        elif action == "status":
            seconds += params.get("wait_seconds", 0)
        try:
            async with asyncio.timeout(seconds):
                writer.write(encode({"workspace": str(self.path), "action": action, **params}))
                await writer.drain()
                reply = json.loads(await reader.readline())
            if "error" in reply:
                raise BridgeError(reply["error"])
            return reply["value"]
        except (ValueError, KeyError, OSError, TimeoutError):
            if action == "call":
                raise BridgeError(UNKNOWN) from None
            raise BridgeError(
                "The local Colab service stopped responding. Check colab-mcp status."
            ) from None
        finally:
            writer.close()
            with contextlib.suppress(OSError):
                await writer.wait_closed()


def copy_code(code):
    """Never put the private code in command arguments, files, or MCP responses."""
    try:
        subprocess.run(
            ["/usr/bin/pbcopy"],
            input=code.encode("ascii"),
            check=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=3,
        )
    except (OSError, subprocess.SubprocessError):
        raise BridgeError(
            "Could not copy the code. Run colab-mcp pair --copy in a local Mac terminal."
        ) from None


def port_hint(status):
    port = status.get("listener_port")
    if type(port) is not int or not 1 <= port <= 65535:
        return ""
    return (
        f"Check that the digits after & in Colab match port {port}. "
        "Different digits point to another port. Keep the full code private. "
    )


async def connection_status(workspace, wait_seconds=0):
    """Interpret listener counters consistently for CLI and MCP clients, including older listeners."""
    status = await workspace.request("status", wait_seconds=wait_seconds)
    if status["connected"]:
        return status
    if status["state"] == "not_started":
        step = NOT_PAIRED
    elif status["state"] == "handshaking":
        step = "The tab reached this Mac. Wait for the MCP handshake."
    elif status.get("last_error"):
        step = status["last_error"]
    elif status.get("tcp_connections") == 0:
        step = (
            f"No connection has reached this listener. {port_hint(status)}"
            "If the dialog stayed open, check whether Connect was enabled. "
            "If it closed with matching digits, check Colab's local network permission in the browser. "
            f"Stop if the browser reports a block. {FRESH_TAB_HELP}"
        )
    elif status.get("tcp_connections") and status.get("upgrade_requests") == 0:
        step = (
            "This listener received TCP traffic but no WebSocket upgrade request. "
            "A local probe or an interrupted connection can cause this. Check for a browser warning. "
            + port_hint(status)
        )
    else:
        step = "Waiting for the Colab tab. " + port_hint(status) + FRESH_TAB_HELP
    return {**status, "next_step": step.strip()}


async def prepare(workspace, copy):
    status = await workspace.request("pair")
    code = status.pop("pairing_code", None)
    copied = False
    if not status["connected"] and status["state"] == "awaiting_pairing" and copy:
        if not code:
            raise BridgeError("Pairing is unavailable. Check colab-mcp status.")
        copy_code(code)
        copied = True
    if status["connected"]:
        message = "Already connected. Inspect get_colab_notebook_tools before using this notebook."
    elif status["state"] == "handshaking":
        message = "The tab is connecting. Check get_colab_connection_status(wait_seconds=30)."
    else:
        # Older listeners don't report issuance. Never infer a new code from a clipboard write.
        message = "Reusing the same pending code. " if status.get("pairing_reused") else ""
        if copied:
            message += "Pairing code copied to the Mac clipboard. "
        else:
            message += "Run colab-mcp pair --copy in this workspace to copy the private code. "
        message += port_hint(status) + PAIR_HELP
    return {**status, "result": status["connected"], "copied": copied, "instructions": message}


class Service:
    def __init__(self, workspace, frontend):
        self.workspace = workspace
        self.frontend = frontend
        self.stop = asyncio.Event()
        self.code_issued = False
        self.last_use = time.monotonic()
        self.watchers = set()
        self.frontend.on_change = self.announce

    def announce(self, target=None):
        """Only send public revision markers. A slow client can't stall Colab."""
        marker = encode(
            {
                "connection_id": self.frontend.connection_id,
                "tool_revision": self.frontend.tool_revision,
            }
        )
        for writer in (target,) if target else tuple(self.watchers):
            if writer.is_closing() or writer.transport.get_write_buffer_size() > 65536:
                writer.close()
                continue
            try:
                writer.write(marker)
            except OSError:
                writer.close()

    async def dispatch(self, request):
        if request.get("workspace") != str(self.workspace.path):
            raise BridgeError("Mismatched workspace. No operation was sent.")
        action = request.get("action")
        tab = self.frontend
        self.last_use = time.monotonic()
        base = {"workspace": str(self.workspace.path), "version": VERSION}
        if action == "pair":
            result = {**base, **tab.status()}
            if result["state"] == "awaiting_pairing":
                result.update(pairing_code=tab.pairing_code(), pairing_reused=self.code_issued)
                self.code_issued = True
            return result
        if action == "status":
            wait = request.get("wait_seconds", 0)
            if type(wait) is not int or not 0 <= wait <= 45:
                raise BridgeError("wait_seconds must be an integer from 0 to 45.")
            if wait:
                # Bound this caller only. No shared handshake task is cancelled.
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(tab.ready.wait(), wait)
            return {**base, **tab.status()}
        if action == "tools":
            return {**base, **await tab.catalog(request.get("refresh", False))}
        if action == "call":
            if self.stop.is_set():
                raise BridgeError("Bridge is shutting down. No call was sent.")
            return await tab.call(request["connection_id"], request["tool_name"], request["arguments"])
        if action == "stop":
            if tab.busy.locked():
                raise BridgeError("A notebook operation is in progress. The bridge was left running.")
            self.stop.set()
            return {"state": "stopping", "workspace": str(self.workspace.path)}
        raise BridgeError("Unsupported local Colab command.")

    async def handle(self, reader, writer):
        try:
            try:
                async with asyncio.timeout(5):
                    request = json.loads(await reader.readline())
                if request.get("action") == "watch" and request.get("workspace") == str(
                    self.workspace.path
                ):
                    self.watchers.add(writer)
                    self.announce(writer)
                    await reader.read(1)
                    return
                reply = encode({"value": await self.dispatch(request)})
            except BridgeError as exc:
                reply = encode({"error": str(exc)})
            except Exception:
                reply = encode(
                    {"error": "Local Colab request failed. Check the connection before retrying."}
                )
            writer.write(reply)
            await writer.drain()
        except (OSError, ConnectionError):
            pass
        finally:
            self.watchers.discard(writer)
            writer.close()

    async def run(self):
        async with (
            self.frontend.listen(),
            await asyncio.start_unix_server(self.handle, path=self.workspace.sock, limit=WIRE_LIMIT),
        ):
            os.chmod(self.workspace.sock, 0o600)
            while not self.stop.is_set():
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(self.stop.wait(), timeout=30)
                ttl = PAIRED_IDLE_SECONDS if self.frontend.ready.is_set() else IDLE_SECONDS
                if not self.frontend.busy.locked() and time.monotonic() - self.last_use >= ttl:
                    break
            for writer in tuple(self.watchers):
                writer.close()


async def serve(workspace):
    from .frontend import Frontend

    os.umask(0o077)
    logging.disable(logging.CRITICAL)
    workspace.check(create=True)
    with open(workspace.directory / "owner.lock", "a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return  # A concurrent connect already owns this workspace.
        service = Service(workspace, Frontend())
        for signum in (signal.SIGINT, signal.SIGTERM):
            asyncio.get_running_loop().add_signal_handler(signum, service.stop.set)
        await service.run()
