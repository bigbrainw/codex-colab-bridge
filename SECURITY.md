# Security policy

Please do not disclose pairing tokens, notebook URLs containing `mcpProxyToken`, notebook contents or tool results in public issues.

For a suspected security vulnerability, open a private GitHub security advisory for this repository when available. If advisories are unavailable, contact the repository owner privately through GitHub before opening a public issue.

The bridge is designed to keep the pairing token out of MCP responses and to accept only the two Google Colab origins, the `mcp` WebSocket subprotocol and a valid random token.
