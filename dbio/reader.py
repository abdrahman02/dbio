"""Membaca CSV dan menerapkan normalisasi + filter."""
from __future__ import annotations

import csv

from .errors import DbioError
from .filters import build_where, evaluate
from .models import FileSpec, Row
from .normalize import NUMERIC, normalize

def load_rows(file_spec: FileSpec, spec: dict[str, dict[str, str]],
              single_unique: set[str]) -> tuple[list[str], list[Row], int, int, dict[str, str]]:
    if not file_spec.path.exists():
        raise DbioError(f"file tidak ditemukan: {file_spec.path}")
    with file_spec.path.open(newline="", encoding="utf-8-sig") as handle:
        reader = csv.DictReader(handle)
        columns = list(reader.fieldnames or [])
        raw_rows = list(reader)

    if columns != list(spec):
        raise DbioError(
            f"{file_spec.path.name}: kolom/urutan berbeda dari tabel {file_spec.table}\n"
            f"  hanya di CSV  : {sorted(set(columns) - set(spec))}\n"
            f"  hanya di tabel: {sorted(set(spec) - set(columns))}"
        )

    prepared: list[Row] = []
    notes: dict[str, str] = {}
    blank = 0
    for index, raw_row in enumerate(raw_rows, start=2):
        if not any((v or "").strip() for v in raw_row.values()):
            blank += 1
            continue
        values: dict[str, str | None] = {}
        for column in columns:
            value, problem = normalize(raw_row.get(column), spec[column], column in single_unique)
            values[column] = value
            if problem:
                notes[column] = problem
        prepared.append(Row(values, file_spec.path.name, index))

    if file_spec.wheres:
        condition = build_where(" AND ".join(f"({w})" for w in file_spec.wheres), spec)
        numeric = {c for c, m in spec.items() if m["kind"] in NUMERIC}
        kept = [row for row in prepared if evaluate(condition, row.values, numeric)]
        skipped_filter = len(prepared) - len(kept)
        prepared = kept
    else:
        skipped_filter = 0

    return columns, prepared, skipped_filter, blank, notes
