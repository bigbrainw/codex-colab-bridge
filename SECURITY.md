# Security policy

Please do not disclose pairing tokens, notebook URLs containing `mcpProxyToken`, notebook contents or tool results in public issues.

[Report a suspected vulnerability privately on GitHub](https://github.com/bigbrainw/codex-colab-bridge/security/advisories/new). Include the bridge version and steps to reproduce with a simulated notebook or dummy data.

The bridge is designed to keep the pairing token out of MCP responses and to accept only the two Google Colab origins, the `mcp` WebSocket subprotocol and a valid random token.
