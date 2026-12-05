#!/usr/bin/env python3
"""Kompatibilitas: `python dbio.py` menjalankan paket dbio."""

import sys

from dbio.cli import main

if __name__ == "__main__":
    sys.exit(main())
