"""Isolated entry point, run with the installed Colab tool's Python and -I."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from colab_bridge.cli import main

if __name__ == "__main__":
    main()
