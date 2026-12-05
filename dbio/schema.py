"""Metadata tabel: kolom, index, primary key, kolom versi."""
from __future__ import annotations

from .connection import CFG, mysql
from .errors import DbioError
from .normalize import INT_BITS, RULES

def load_spec(table: str) -> dict[str, dict[str, str]]:
    out = mysql(
        "SELECT COLUMN_NAME, COLUMN_TYPE, IS_NULLABLE FROM information_schema.COLUMNS "
        f"WHERE TABLE_SCHEMA='{CFG['schema']}' AND TABLE_NAME='{table}' ORDER BY ORDINAL_POSITION"
    )
    spec: dict[str, dict[str, str]] = {}
    for line in out.rstrip("\n").split("\n"):
        if not line.strip():
            continue
        name, col_type, nullable = line.split("\t")
        spec[name] = {"kind": col_type.split("(")[0], "full": col_type, "nullable": nullable}
    if not spec:
        raise DbioError(f"tabel {CFG['schema']}.{table} tidak ditemukan")
    return spec

def load_unique_indexes(table: str) -> dict[str, list[str]]:
    out = mysql(
        "SELECT INDEX_NAME, COLUMN_NAME FROM information_schema.STATISTICS "
        f"WHERE TABLE_SCHEMA='{CFG['schema']}' AND TABLE_NAME='{table}' AND NON_UNIQUE=0 "
        "ORDER BY INDEX_NAME, SEQ_IN_INDEX"
    )
    indexes: dict[str, list[str]] = {}
    for line in out.rstrip("\n").split("\n"):
        if not line.strip():
            continue
        name, column = line.split("\t")
        indexes.setdefault(name, []).append(column)
    return indexes

def detect_pk(table: str) -> str:
    out = mysql(
        "SELECT COLUMN_NAME FROM information_schema.COLUMNS "
        f"WHERE TABLE_SCHEMA='{CFG['schema']}' AND TABLE_NAME='{table}' AND COLUMN_KEY='PRI'"
    ).split()
    if len(out) != 1:
        raise DbioError(f"tabel {table}: primary key harus tunggal (ditemukan: {out or 'tidak ada'})")
    return out[0]

def detect_version_column(table: str, spec: dict[str, dict[str, str]]) -> str | None:
    """Kolom versi hanya dipakai bila profil/CLI menyebutkannya (tanpa tebakan)."""
    explicit = RULES.get("version_column")
    if explicit:
        if explicit not in spec:
            raise DbioError(f"kolom versi {explicit!r} tidak ada di tabel {table}")
        return explicit
    pattern = RULES.get("version_pattern")
    if not pattern:
        return None
    candidate = str(pattern).format(table=table)
    if candidate in spec and spec[candidate]["kind"] in INT_BITS:
        return candidate
    return None
