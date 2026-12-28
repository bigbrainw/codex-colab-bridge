# Contributing

Bug reports, reproductions and focused fixes are welcome.

## Before opening an issue

Use the [pairing report form](https://github.com/bigbrainw/codex-colab-bridge/issues/new?template=pairing.yml) for connection issues. Include your macOS, browser and MCP client versions, and mention whether Colab showed a read-only code or **Connect separate tabs**.

Run `colab-mcp doctor --redact` in the affected project before and after a single attempt. Review both reports before posting. Keep full status reports, pairing codes, notebook URLs, cells and results private. For sensitive reports, see [Security](SECURITY.md).

## Development

```sh
python3.13 -m venv .venv
. .venv/bin/activate
python -m pip install . ruff
ruff check .
ruff format --check .
export COLAB_BRIDGE_TEST_COMMAND="$(command -v colab-mcp)"
python -m unittest discover -s tests -v
```

Reinstall with `python -m pip install .` after making changes to test the packaged command. The tests use a local simulated Colab WebSocket client. They do not access Google, launch a browser, change the clipboard or execute notebook code. The Codex discovery test runs when the Codex CLI is available.

Keep changes small, preserve the pairing privacy guarantees and add a regression test for behavior changes.
