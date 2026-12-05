"""Aturan normalisasi nilai CSV."""
from __future__ import annotations

import re

DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")

TIME_RE = re.compile(r"^\d{1,3}:\d{2}:\d{2}$")

TIMEDELTA_RE = re.compile(r"^(?:\d+ days? )?(\d{2}:\d{2}:\d{2})$")

INT_RE = re.compile(r"^-?\d+$")

FLOAT_RE = re.compile(r"^-?\d+(\.\d+)?$")

INT_BITS = {"tinyint": 8, "smallint": 16, "mediumint": 24, "int": 32, "bigint": 64}

NUMERIC = set(INT_BITS) | {"double", "float", "decimal"}

RULES = {
    "date_empty": "null",           # "null" | "keep"
    "timedelta_to_time": False,     # True = ubah "0 days HH:MM:SS" jadi jam
    "empty_unique_varchar": "keep", # "null" | "keep"
    "version_pattern": None,        # contoh: "{table}versi"
    "version_column": None,         # override eksplisit dari CLI
}

def normalize(raw: str | None, meta: dict[str, str], unique_single: bool) -> tuple[str | None, str | None]:
    value = "" if raw is None else raw.strip()
    kind = meta["kind"]

    if kind in ("date", "datetime", "timestamp"):
        if DATE_RE.match(value):
            return value, None
        if not value:
            if RULES["date_empty"] == "null":
                return None, None
            return "", "kosong dibiarkan (profil: date_empty=keep)"
        return None, f"{value!r} bukan tanggal valid"

    if kind == "time":
        if TIME_RE.match(value):
            return value, None
        if not value:
            return None, None
        fixed = TIMEDELTA_RE.sub(r"\1", value)
        if TIME_RE.match(fixed):
            if not RULES["timedelta_to_time"]:
                return None, (f"{value!r} format timedelta; aktifkan "
                              f"timedelta_to_time di profil untuk mengubahnya")
            return fixed, f"{value!r} -> {fixed!r}"
        return None, f"{value!r} bukan jam valid"

    if kind in NUMERIC:
        if not value:
            return None, None
        if kind in INT_BITS:
            if not INT_RE.match(value):
                return value, f"{value!r} bukan integer"
            bits = INT_BITS[kind]
            low, high = -(2 ** (bits - 1)), 2 ** (bits - 1) - 1
            return value, None if low <= int(value) <= high else f"{value} di luar range {meta['full']}"
        return value, None if FLOAT_RE.match(value) else f"{value!r} bukan angka"

    problem = None
    if kind in ("varchar", "char"):
        limit = int(re.search(r"\((\d+)\)", meta["full"]).group(1))
        if len(value) > limit:
            problem = f"panjang {len(value)} > {limit}"
    if meta["nullable"] == "NO" and value == "":
        problem = "kosong pada kolom NOT NULL"
    if value == "" and unique_single:
        if RULES["empty_unique_varchar"] == "null":
            return None, problem
        sisa = "kosong dipertahankan; unique index bisa bentrok"
        return "", (f"{problem}; {sisa}" if problem else sisa)
    return value, problem
