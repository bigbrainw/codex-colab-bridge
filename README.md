# Codex Colab Bridge

[![Tests](https://github.com/bigbrainw/codex-colab-bridge/actions/workflows/test.yml/badge.svg)](https://github.com/bigbrainw/codex-colab-bridge/actions/workflows/test.yml)
[![License MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)

Pair Codex with a Google Colab notebook you already have open. The bridge runs on your Mac, keeps a pending pairing alive across client timeouts, and shows how far the browser got if Colab stays on **Connecting to local Colab MCP server**.

This is an independent community project. It uses Colab’s built-in MCP command and does not open or control a browser. The standalone installation needs no Google MCP package, browser extension, API key, or additional Google login.

## Install on macOS

Use [uv](https://docs.astral.sh/uv/getting-started/installation/) and the [Codex CLI](https://developers.openai.com/codex/cli/). The bridge requires Python 3.13 or later. Pairing uses the macOS clipboard. The browser and bridge must run on the same machine.

```sh
uv tool install --python 3.13 git+https://github.com/bigbrainw/codex-colab-bridge.git
"$(uv tool dir --bin)/colab-mcp" doctor --redact
codex mcp add colab-mcp -- "$(uv tool dir --bin)/colab-mcp"
```

If you already have a `colab-mcp` command, [check the migration steps](#replace-an-existing-installation) first. If Codex already points to that exact executable, skip `codex mcp add`. Check with `codex mcp get colab-mcp`. Start a fresh Codex session in your project so it loads the current server.

## Pair an existing notebook

1. In Codex, ask **“Connect to Colab and list the available tools. Leave the notebook unchanged.”** If pairing is needed, the bridge copies a private code to your Mac clipboard.
2. In the intended notebook, choose **Tools → Command palette** (⌘⇧P), search for **MCP**, select **Connect to a local Colab MCP server**, paste the code, and click **Connect**. Review any browser permission prompt yourself.
3. Codex checks the connection and lists the tools that the notebook actually offers. You can also run `colab-mcp status --wait 30` in the same directory. Look for `"connected": true` and a positive `tool_count`.

Pairing establishes access to the tab. It neither verifies the notebook’s identity nor starts a Python runtime. Confirm the intended notebook before authorizing edits or execution.

### Use the same notebook in another Codex session

Open the second session in the same project directory and ask it to check `get_colab_connection_status`. Both sessions share one pairing. If the first session is still waiting, finish the browser step once. After connection, each session can call `get_colab_notebook_tools` to see the current tools even if its initial list was cached. Stopping the bridge disconnects both sessions.

## Stuck on “Connecting to local Colab MCP server”

Run `colab-mcp status` in the same directory as Codex. In the Colab dialog, **compare just the digits after `&`** with `listener_port`. Keep the full code private. A mismatch means the tab targets a different port. Matching digits alone cannot verify the private part of the code.

| What happened after Connect? | What to check |
| --- | --- |
| The dialog stayed open | Check whether the **Connect** button is enabled. The editable field expects the entire code, including the digits after `&`. |
| The dialog closed, the digits match, and `tcp_connections` is zero | On the same Mac, check the browser’s site permissions for Colab and look for a local network access message. If the browser blocks access, stop and review the message. |
| The digits differ or the code is locked to an expired listener | Follow the fresh tab steps below. Clicking the read-only field can copy the cached code over your current clipboard. |

### Clear a stale pairing without closing the original tab

Colab can save the token and port in [tab session storage](https://developer.mozilla.org/en-US/docs/Web/API/Window/sessionStorage) before attempting the connection. **Connect separate tabs** displays this saved code. Reloading, duplicating the tab, or reopening the dialog can reuse it.

1. Save your edits and leave the original tab open. Press **⌘T** for a fresh tab.
2. Open the same notebook from Colab’s **Recent** list or use its URL with the `#` fragment removed. Old `mcpProxyToken` and `mcpProxyPort` fragments can restore a stale pairing.
3. Open **Connect to a local Colab MCP server** in the new tab. Once the field is editable, run `colab-mcp pair --copy` in the same project as Codex. This order prevents copying a URL from overwriting the code. Paste the code and click **Connect**.
4. Compare `colab-mcp status` before and after the attempt. If your browser reports a local access block, review Colab’s site permission before trying again. Keep browser security protections enabled.

### Read the connection diagnostics

`awaiting_pairing` alone cannot tell you whether the browser reached this listener. The counters below accumulate for the life of the service. Compare the **change** across one attempt.

| Observation | What to check |
| --- | --- |
| `tcp_connections` stays at zero | No socket reached this listener. Check the project directory, cached tab, and browser’s local access permission. |
| `tcp_connections` increases but `upgrade_requests` does not | A local connection opened without a WebSocket upgrade request. It may have been a probe or an interrupted attempt. |
| `upgrade_requests` increases but `websocket_upgrades` does not | Check `last_error` locally for a rejected code, origin, or subprotocol. |
| `state` is `handshaking` | A socket was accepted. Wait for MCP initialization and tool discovery. |
| `state` is `connected` | The tab advertised tools. Run `colab-mcp tools` to see their schemas. |

Still stuck? [Open a pairing issue](https://github.com/bigbrainw/codex-colab-bridge/issues/new?template=pairing.yml) with the output of `colab-mcp doctor --redact`. Review the report before posting. Never share the code, notebook URL, or cell contents.

## Commands and workspace isolation

| Command | Effect |
| --- | --- |
| `colab-mcp` | Serve MCP over stdio. Discovery alone starts no listener. |
| `colab-mcp pair --copy` | Start or reuse this project’s pairing and copy a code if needed. |
| `colab-mcp status --wait 30` | Wait up to 30 seconds. A timeout leaves the pairing available. |
| `colab-mcp tools` | Inspect the connected tab’s tool schemas. |
| `colab-mcp doctor --redact` | Check dependencies, loopback binding, and status without printing local paths, port, identifiers, or free-form errors. |
| `colab-mcp stop` | Close this project’s bridge and invalidate its code. The Colab runtime stays untouched. |

Each resolved working directory gets its own listener. To use the same one from another directory, put `--workspace /absolute/project/path` before the command. Clients in one directory share a tab. Idle services expire after 30 minutes while unpaired or eight hours while paired. A busy operation prevents shutdown.

### MCP tools

- `open_colab_browser_connection` prepares the pairing or reuses a connected tab. When `pairing_reused` is true, the listener is offering the same code again. Older listeners omit this field. Set `copy_to_clipboard=false` to preserve the clipboard and run `colab-mcp pair --copy` manually when ready.
- `get_colab_connection_status` accepts `wait_seconds` from 0 to 45. A cancelled wait does not cancel the listener. While disconnected, `next_step` reports what the listener observed and what to check.
- `get_colab_notebook_tools` returns schemas and a `connection_id`. Use `refresh=true` to ask the tab again.
- `call_colab_tool` forwards one advertised `tool_name` with its `arguments` and the current `connection_id`. These four entry points stay available if an MCP client caches its startup tool list.

Clients that refresh their catalog can also see the notebook’s native tools. A reconnect changes the connection ID and invalidates old calls. After a disconnect or a 50-second tool timeout, inspect the notebook before retrying. The bridge never automatically replays an operation with an unknown outcome.

## Replace an existing installation

Check `uv tool list` and `command -v colab-mcp`. Google’s `colab-mcp` and this project’s `codex-colab-bridge` publish the same command. If you installed the optional legacy overlay with `python3 install.py`, first run `python3 install.py --restore` in that checkout while the Google installation is still present.

To replace **Google’s uv tool**, finish active notebook operations and close old MCP clients. Run these commands only if `uv tool list` identifies `colab-mcp` as the old Google package.

```sh
uv tool uninstall colab-mcp
uv tool install --python 3.13 git+https://github.com/bigbrainw/codex-colab-bridge.git
"$(uv tool dir --bin)/colab-mcp" doctor --redact
```

If a client uses `uvx git+https://github.com/googlecolab/colab-mcp`, change that server’s command to the absolute output of `command -v colab-mcp` and clear its arguments. Restart the client. Project-specific MCP settings may override global settings.

To update the standalone bridge, stop idle listeners in the projects you use, run `uv tool upgrade codex-colab-bridge`, and restart your MCP clients. To remove it, run `uv tool uninstall codex-colab-bridge`. Remove the registration with `codex mcp remove colab-mcp` if you no longer use a Colab server.

## How it works

The bridge reserves one port across the available IPv4 and IPv6 loopback addresses, creates a fresh MCP session for each accepted socket, and separates the listener lifetime from individual stdio requests. These choices address [split ports](https://github.com/googlecolab/colab-mcp/issues/123), [cancelled initialization](https://github.com/googlecolab/colab-mcp/issues/122), and clients that cache the initial tool list.

Only `https://colab.research.google.com` and `https://colab.google.com` are accepted, with the `mcp` WebSocket subprotocol and a valid random token. A user-private Unix socket under `~/.local/state/colab-mcp-bridge/` handles local requests. Pairing credentials and notebook results are never written to that directory. The browser, clipboard, and MCP client can retain sensitive data. See [Security](SECURITY.md).

## Contribute

[Report a bug or send a fix](CONTRIBUTING.md). Tests cover real local sockets, a simulated notebook, and optional Codex discovery. They do not require a Google account. Reports from live Colab sessions are especially useful because browser permissions and tab storage vary independently of the bridge.

[MIT license](LICENSE) · [Google’s Colab MCP project](https://github.com/googlecolab/colab-mcp) · [Existing-notebook pairing](https://github.com/googlecolab/colab-mcp/issues/75)
