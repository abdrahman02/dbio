"""Entry point `python -m dbio`."""

import sys

from .cli import main

if __name__ == "__main__":
    sys.exit(main())
