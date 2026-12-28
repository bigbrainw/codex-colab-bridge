# Colab MCP bridge for Codex

This is an independent, open-source repair layer for Google's Colab MCP server. It keeps the upstream command and its Python environment intact while fixing local pairing reliability for Codex on macOS.

The bridge is intended for macOS because its private pairing-code workflow uses the system clipboard and a local Unix control socket. It does not launch, inspect or control a browser.

## Install

Install Google's upstream launcher first, then clone this repository and run the repair installer.

```sh
uv tool install git+https://github.com/googlecolab/colab-mcp
git clone https://github.com/bigbrainw/codex-colab-bridge.git
cd codex-colab-bridge
python3 install.py
```

The installer verifies the existing upstream `~/.local/bin/colab-mcp` link, stages a tested immutable snapshot and atomically replaces that link. Use `python3 install.py --restore` to return to the upstream launcher.

Start a fresh Codex session in the project where you want to work. Ask it **“Use Colab MCP to connect and tell me when the notebook tools are available.”**

1. Codex calls `open_colab_browser_connection`. If pairing is needed, this replaces the Mac clipboard with a private pairing code. The code stays out of the chat.
2. In the intended notebook, open **Tools → Command palette** (⌘⇧P). Search **MCP** and select **Connect to a local Colab MCP server**. Paste the code and click **Connect**. Review any normal browser permission prompt yourself.
3. Codex checks `get_colab_connection_status` and `get_colab_notebook_tools`. A successful connection means Colab answered MCP initialization and advertised tools. Python runtime status and the notebook's identity are separate checks.

This uses Colab's existing-tab pairing flow. It never launches or controls a browser. If a browser blocks local access, stop at that prompt and resolve it through the supported browser settings. Avoid changing browser security settings to force a connection. Keep pairing codes private.

## Stuck on “Connecting to local Colab MCP server”

If the dialog shows **Connect separate tabs** or a **read-only token**, Colab may be retrying an old port. Colab stores the token and port in the tab's [session storage](https://developer.mozilla.org/en-US/docs/Web/API/Window/sessionStorage) before it tries to connect. Reopening the dialog, reloading the page or using **Duplicate Tab** can preserve both values even after the local service has expired or the project has changed.

1. Keep the original tab open and make sure your edits are saved. Press **⌘T** to create a new browser tab on this Mac.
2. Open the same notebook from Colab's **Recent** list or use its notebook URL with the `#` and everything after it removed. Old `mcpProxyToken` and `mcpProxyPort` fragments can restore the stale pairing.
3. In the new tab, use **Tools → Command palette → Connect to a local Colab MCP server**. When the token field is editable, have Codex copy the pairing code again from the intended project or run `~/.local/bin/colab-mcp pair --copy` there. This order keeps copying the notebook URL from overwriting the code. Paste the code and click **Connect**.
4. Check `~/.local/bin/colab-mcp status --wait 30` in that project. Look for `connected: true` and a nonzero `tool_count`. If the browser reports a local access block, stop and review the site permission for Colab. Keep the code and any connection URL private.

## Quick recovery

Run these from the **same working directory as Codex**. They never allocate a runtime.

| Situation | Command or action |
|---|---|
| You want to check the connection | `~/.local/bin/colab-mcp status` |
| You need the code again | `~/.local/bin/colab-mcp pair --copy` |
| You want to wait for pairing | `~/.local/bin/colab-mcp status --wait 30` |
| You want to see the notebook's tool schemas | `~/.local/bin/colab-mcp tools` |
| You want to switch notebooks or invalidate the code | `~/.local/bin/colab-mcp stop` then pair again |
| You suspect a local installation issue | `~/.local/bin/colab-mcp doctor` |
| Codex still shows only one tool or launches a scratch tab | Start a fresh Codex session. Check `codex mcp get colab-mcp` for a project override. |
| You are working from another terminal directory | Put `--workspace /absolute/project/path` before the subcommand. |

The local service starts on a connection request. A directory gets one service, shared by clients using the same resolved working directory. A different directory gets a separate pairing. Unpaired services expire after 30 minutes without client activity. Paired services expire after eight hours without client activity. Restarting the service requires a fresh code. Closing the local service leaves the Colab runtime alone.

## Agent calls

* `open_colab_browser_connection()` reuses a connected tab. For a pending connection, relay the returned instructions to the user immediately. `copy_to_clipboard=false` avoids clipboard changes.
* `get_colab_connection_status(wait_seconds=30)` waits for just that request. Allowed waits are 0–45 seconds. If the wait expires, the pairing stays valid. A pending pairing has `connected=false` and `state=awaiting_pairing`.
* `get_colab_notebook_tools()` returns the actual tools, input schemas and a `connection_id`. Connected clients receive tool-list notifications on pairing, disconnection and changes announced by Colab, even after the last status wait ends. Use `refresh=true` to request fresh schemas manually.
* `call_colab_tool(connection_id=…, tool_name=…, arguments=…)` forwards one advertised tool with its exact input schema. This works when the client caches its startup tool list. Clients that refresh their tools also see the notebook's native tool names.

Check the intended target and obtain the user's authorization before editing or executing. A reconnect changes the connection ID. The bridge rejects stale calls, serializes notebook access and never automatically replays calls. After a disconnect or a 50-second tool timeout, inspect the notebook before retrying. An operation can outlive the client.

## Installation and rollback

Codex's default command on this Mac is `~/.local/bin/colab-mcp`. The installer checks the existing uv link, stages a copy under `~/.local/share/colab-mcp-bridge/releases/`, verifies it and atomically replaces that command's symlink. Direct shell use of that command also uses the repair. Codex configuration, other client settings and project-specific launchers are unchanged. The original package and its Python environment remain under `~/.local/share/uv/tools/colab-mcp/`. A uv reinstall may reset the symlink.

Run from this folder.

```sh
# Test source, including local simulated Colab handshakes
~/.local/share/uv/tools/colab-mcp/bin/python -m unittest discover -s tests -v

# Install or update from source
python3 install.py

# Restore the original Google command if needed
python3 install.py --restore
```

Stop any idle workspace connection you want to replace before updating or restoring. Open fresh Codex sessions afterward. The suite also tests real Codex tool discovery when the repair is installed. It uses disposable homes and a simulated notebook. No test accesses Google, changes the clipboard, starts a model or runs notebook code.

## Why the bridge exists

Google's installed server opened two different ephemeral ports for IPv4 and IPv6 while advertising one. Its 60-second wait also cancelled the shared initialization task, leaving subsequent attempts unable to finish. This bridge reserves the same port on available loopback interfaces, gives each socket a fresh MCP session, and keeps the listener independent of individual requests or stdio clients.

Only the two upstream Colab origins, the MCP WebSocket subprotocol and a valid random pairing token are accepted. The local control channel uses an owner-only Unix socket inside a private directory under `~/.local/state/colab-mcp-bridge/`. No pairing token, cell contents or notebook results are written there. The browser and the clipboard may retain a code until the user replaces it.

[Google's upstream server](https://github.com/googlecolab/colab-mcp) · [Existing notebook pairing steps](https://github.com/googlecolab/colab-mcp/issues/75) · [Timeout failure](https://github.com/googlecolab/colab-mcp/issues/122) · [Dual-stack port mismatch](https://github.com/googlecolab/colab-mcp/issues/123)
