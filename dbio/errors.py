"""Tipe error yang bisa ditampilkan ke pengguna."""
from __future__ import annotations

class DbioError(Exception):
    """Kesalahan yang sudah bisa dijelaskan ke pengguna (tanpa traceback)."""
