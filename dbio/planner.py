"""Menyusun rencana import: status PK, guard versi, relasi, pratinjau."""
from __future__ import annotations

from .connection import CFG, mysql, sql_quote
from .errors import DbioError
from .models import RefResult, RefSpec, Row, Settings, TablePlan
from .normalize import NUMERIC
from .schema import detect_pk, detect_version_column, load_spec, load_unique_indexes

def fetch_existing(pk: str, table: str, ids: list[str]) -> dict[str, list[str]]:
    if not ids:
        return {}
    out = mysql(f"SELECT * FROM {CFG['schema']}.{table} "
                f"WHERE `{pk}` IN ({','.join(sql_quote(i) for i in ids)})")
    rows = {}
    for line in out.rstrip("\n").split("\n"):
        if line:
            parts = line.split("\t")
            rows[parts[0]] = parts
    return rows

def build_table_plan(table: str, rows: list[Row], columns: list[str],
                     settings: Settings) -> TablePlan:
    spec = load_spec(table)
    indexes = load_unique_indexes(table)
    pk = detect_pk(table)
    version_column = detect_version_column(table, spec) if settings.guard_version else None

    ids = [str(row.values[pk]) for row in rows if row.values[pk] is not None]
    existing = fetch_existing(pk, table, ids)

    insert_rows = [row for row in rows if str(row.values[pk]) not in existing]
    update_rows = [row for row in rows if str(row.values[pk]) in existing]

    changed: set[str] = set()
    if update_rows and len(update_rows) <= 500:
        for row in update_rows:
            db_values = existing[str(row.values[pk])]
            for position, column in enumerate(columns):
                db_value = db_values[position]
                db_value = None if db_value == "NULL" else db_value
                if not values_equal(db_value, row.values[column], spec[column]["kind"]):
                    changed.add(column)
    elif update_rows:
        changed.update(columns)

    issues = []
    checked = 0
    if version_column:
        for row in update_rows:
            db_values = existing[str(row.values[pk])]
            position = columns.index(version_column)
            db_version = db_values[position]
            csv_version = row.values[version_column]
            if db_version in (None, "NULL") or csv_version in (None, ""):
                continue
            try:
                checked += 1
                if int(csv_version) < int(db_version):
                    issues.append((str(row.values[pk]), csv_version, db_version))
            except ValueError:
                continue

    return TablePlan(table, pk, columns, spec, insert_rows, update_rows,
                     sorted(changed), version_column, issues, checked)

def values_equal(db_value: str | None, csv_value: str | None, kind: str) -> bool:
    if db_value is None and csv_value is None:
        return True
    if db_value is None or csv_value is None:
        return False
    if kind in NUMERIC:
        try:
            return float(db_value) == float(csv_value)
        except ValueError:
            return db_value == csv_value
    return db_value == csv_value

def check_refs(refs: list[RefSpec], plans: dict[str, TablePlan],
               imported_by_table: dict[str, list[Row]]) -> list[RefResult]:
    results = []
    for ref in refs:
        child_plan = plans.get(ref.child_table)
        if child_plan is None:
            raise DbioError(f"--ref {ref.child_table}.{ref.child_column}: "
                            f"tabel {ref.child_table} tidak ikut diimport")
        if ref.child_column not in child_plan.spec:
            raise DbioError(f"--ref: kolom {ref.child_table}.{ref.child_column} tidak ada")
        if ref.parent_column not in load_spec(ref.parent_table):
            raise DbioError(f"--ref: kolom {ref.parent_table}.{ref.parent_column} tidak ada")

        child_values = sorted({row.values[ref.child_column] for row in imported_by_table[ref.child_table]
                               if row.values[ref.child_column] is not None})
        if not child_values:
            results.append(RefResult(ref, []))
            continue

        quoted = ",".join(sql_quote(v) for v in child_values)
        out = mysql(f"SELECT DISTINCT `{ref.parent_column}` FROM {CFG['schema']}.{ref.parent_table} "
                    f"WHERE `{ref.parent_column}` IN ({quoted})")
        parent_values = {line.strip() for line in out.split("\n") if line.strip()}
        for row in imported_by_table.get(ref.parent_table, []):
            value = row.values.get(ref.parent_column)
            if value is not None:
                parent_values.add(value)

        missing = [v for v in child_values if v not in parent_values]
        results.append(RefResult(ref, missing))
    return results

def print_plan(plans: dict[str, TablePlan], ref_results: list[RefResult],
               settings: Settings, total_rows: int) -> None:
    total_insert = sum(len(p.insert_rows) for p in plans.values())
    total_update = sum(len(p.update_rows) for p in plans.values())
    print(f"\nRencana import  (schema {CFG['schema']}, "
          f"{'atomic' if settings.atomic else 'per tabel'})")
    print(f"  total baris CSV : {total_rows}")
    print(f"  INSERT          : {total_insert}")
    print(f"  UPDATE          : {total_update}")
    for table, plan in plans.items():
        print(f"  {table:<8}: {len(plan.insert_rows)} INSERT, {len(plan.update_rows)} UPDATE")
        if plan.changed_columns:
            preview = ", ".join(plan.changed_columns[:6])
            if len(plan.changed_columns) > 6:
                preview += f", ... ({len(plan.changed_columns)} kolom)"
            print(f"           kolom berubah: {preview}")

    if ref_results:
        print("\n  Cek relasi:")
        for result in ref_results:
            ref = result.spec
            if result.missing:
                contoh = ", ".join(result.missing[:5])
                print(f"    {ref.child_table}.{ref.child_column} -> "
                      f"{ref.parent_table}.{ref.parent_column}: "
                      f"{len(result.missing)} nilai tidak ditemukan ({contoh})")
            else:
                print(f"    {ref.child_table}.{ref.child_column} -> "
                      f"{ref.parent_table}.{ref.parent_column}: OK")

    checked = [(t, p) for t, p in plans.items() if p.version_column]
    if checked:
        print("\n  Guard versi:")
        for table, plan in checked:
            if plan.version_issues:
                print(f"    {table}: {len(plan.version_issues)} baris versi CSV < DB")
                for pk_value, csv_version, db_version in plan.version_issues[:5]:
                    print(f"      {plan.pk}={pk_value}: CSV {csv_version} < DB {db_version}")
            else:
                print(f"    {table}: OK ({plan.version_checked} baris dibandingkan)")

    print()
    if total_update == 0:
        print("  Tidak ada data lama yang ditimpa (semua INSERT). Backup tidak diperlukan.")
    elif settings.backup == "never":
        print("  Ada data lama yang akan DITIMPA. Backup dinonaktifkan (--no-backup).")
    else:
        print("  Backup disarankan: ada data lama yang akan DITIMPA dan tidak bisa")
        print("  dikembalikan tanpa backup.")

def blocking_issues(plans: dict[str, TablePlan], ref_results: list[RefResult],
                    settings: Settings, force_version: bool) -> list[str]:
    problems = []
    for table, plan in plans.items():
        if plan.version_issues and not force_version:
            problems.append(f"guard versi: {table} punya {len(plan.version_issues)} baris versi turun")
    for result in ref_results:
        if result.missing and result.spec.mode == "fail":
            problems.append(f"relasi: {result.spec.child_table}.{result.spec.child_column} "
                            f"punya {len(result.missing)} nilai yatim")
    return problems
