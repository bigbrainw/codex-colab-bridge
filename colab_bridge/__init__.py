"""A local, notebook-paired Colab MCP bridge for stdio clients."""

VERSION = "1.2.1"
MAX_MESSAGE = 16 * 1024 * 1024
FRESH_TAB_HELP = (
    "If “Connect separate tabs” shows an old code, clicking the read-only field copies it. "
    "Open a new tab (⌘T) and load the saved notebook from Recent or its URL without the # fragment. "
    "Reload and Duplicate Tab can keep the old code."
)
PAIR_HELP = (
    "In the intended Colab notebook, open Tools → Command palette (⌘⇧P), "
    "search MCP and choose Connect to a local Colab MCP server. In an editable field, paste the code "
    "and click Connect once. Review any browser permission prompt yourself. "
    f"{FRESH_TAB_HELP} "
    "If the clipboard changed, run colab-mcp pair --copy in this project."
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
