"""Entry point for python -m colab_bridge and isolated listener subprocesses."""

import sys
from pathlib import Path

if not __package__:
    # Python -I omits the script directory. Only trust this package's parent.
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from colab_bridge.cli import main

if __name__ == "__main__":
    main()
