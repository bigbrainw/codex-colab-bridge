"""A local, notebook-paired Colab MCP bridge for stdio clients."""

VERSION = "1.1.1"
MAX_MESSAGE = 16 * 1024 * 1024
FRESH_TAB_HELP = (
    "If the token is read-only or you see “Connect separate tabs”, Colab may have saved an old code. "
    "Open a new tab (⌘T) and load the same saved notebook from Recent or its URL without the # fragment. "
    "Reload, Duplicate Tab and reopening the dialog can keep the old code. "
    "Run the MCP command in the new tab. If copying the URL replaced the code, copy the code again."
)
PAIR_HELP = (
    f"{FRESH_TAB_HELP} "
    "In the intended Colab notebook, open Tools → Command palette (⌘⇧P), "
    "search MCP, choose Connect to a local Colab MCP server, paste the code "
    "and click Connect. Review any browser permission prompt yourself. "
    "Use get_colab_connection_status(wait_seconds=30) to verify."
)
NOT_PAIRED = (
    "No notebook is connected. Call open_colab_browser_connection once, "
    "give the user its pairing steps, then check get_colab_connection_status."
)
UNKNOWN = (
    "The connection ended or timed out after submission. The outcome is unknown. "
    "Inspect the notebook before retrying. No call was replayed."
)


class BridgeError(Exception):
    """A short error that is safe to display to the agent."""
