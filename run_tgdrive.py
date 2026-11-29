"""PyInstaller entry point: one executable, several modes (see tgdrive/__main__.py)."""
import sys

from tgdrive.__main__ import main

if __name__ == "__main__":
    sys.exit(main())
