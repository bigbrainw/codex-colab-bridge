# Contributing

Bug reports, reproductions and focused fixes are welcome.

## Before opening an issue

Please include:

- macOS version and Python version
- Colab MCP bridge version from `colab-mcp --version`
- output from `colab-mcp doctor`
- the workspace state from `colab-mcp status`
- whether Colab showed a read-only token or **Connect separate tabs**

Never include a pairing token, notebook URL containing pairing parameters, cell contents or notebook results.

## Development

```sh
python3 -m venv .venv
. .venv/bin/activate
python -m pip install -e .
python -m unittest discover -s tests -v
```

The tests use a local simulated Colab WebSocket client. They do not access Google, launch a browser, change the clipboard or execute notebook code.

Keep changes small, preserve the pairing privacy guarantees and add a regression test for behavior changes.
