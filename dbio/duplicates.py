"""Deteksi duplikat dalam satu batch."""
from __future__ import annotations

from .models import Row

def find_duplicates(rows: list[Row], indexes: dict[str, list[str]]) -> list[tuple[str, list[str], tuple, list[Row]]]:
    duplicates = []
    for index_name, columns in indexes.items():
        seen: dict[tuple, Row] = {}
        groups: dict[tuple, list[Row]] = {}
        for row in rows:
            key = tuple(row.values[c] for c in columns)
            if any(value is None for value in key):
                continue
            if key in seen:
                groups.setdefault(key, [seen[key]]).append(row)
            else:
                seen[key] = row
        for key, members in groups.items():
            duplicates.append((index_name, columns, key, members))
    return duplicates

def describe_duplicates(duplicates) -> str:
    lines = []
    for index_name, columns, key, members in duplicates[:10]:
        lokasi = ", ".join(f"{m.source} baris {m.line}" for m in members)
        lines.append(f"  {index_name}({', '.join(columns)}) = {key} -> {lokasi}")
    if len(duplicates) > 10:
        lines.append(f"  ... dan {len(duplicates) - 10} duplikat lain")
    return "\n".join(lines)
