"""Staging sementara: INSERT/LOAD DATA, verifikasi, pembersihan."""
from __future__ import annotations

import csv
import io
import os
import subprocess
import tempfile
from pathlib import Path

from .connection import (CFG, _client_env, _mysql_command, chunked, mysql,
                         sql_literal, sql_quote)
from .errors import DbioError
from .models import Row, Settings, TablePlan
from .normalize import NUMERIC

STAGING = "tmp_imp"

STAGING_STATE: dict = {"schema": STAGING, "owns_schema": True, "map": {}}

FAST_THRESHOLD = 5000

def fast_enabled(settings: Settings, row_count: int) -> bool:
    if settings.fast == "always":
        return True
    if settings.fast == "never":
        return False
    return row_count >= settings.fast_threshold

def fast_csv_text(rows: list[Row], columns: list[str]) -> str:
    """CSV untuk LOAD DATA: NULL ditulis \\N, backslash di-escape."""
    lines = []
    for row in rows:
        values = []
        for column in columns:
            value = row.values[column]
            if value is None:
                values.append("\\N")
            else:
                values.append(value.replace("\\", "\\\\"))
        lines.append(values)
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\n", quoting=csv.QUOTE_MINIMAL)
    writer.writerows(lines)
    return buffer.getvalue()

def load_fast(table: str, rows: list[Row], columns: list[str]) -> None:
    server = mysql("SHOW VARIABLES LIKE 'local_infile'").strip().split("\t")[-1]
    if server.upper() != "ON":
        raise DbioError("server local_infile=OFF; jalankan dengan --no-fast")

    data = fast_csv_text(rows, columns).encode("utf-8")
    local_tmp = None
    if CFG["backend"] == "docker":
        remote = f"/tmp/dbio_fast_{table}_{os.getpid()}.csv"
        copy = subprocess.run(["docker", "exec", "-i", CFG["container"], "sh", "-c", f"cat > {remote}"],
                              input=data, capture_output=True)
        if copy.returncode != 0:
            raise DbioError(f"gagal menyalin CSV ke container: {copy.stderr.decode().strip()}")
    else:
        import tempfile
        handle = tempfile.NamedTemporaryFile(prefix=f"dbio_fast_{table}_", suffix=".csv", delete=False)
        handle.write(data)
        handle.close()
        local_tmp = handle.name
        remote = local_tmp

    try:
        column_sql = ", ".join(f"`{c}`" for c in columns)
        statement = (
            f"LOAD DATA LOCAL INFILE '{remote}' INTO TABLE {staging_ref(table)} "
            "CHARACTER SET utf8mb4 "
            "FIELDS TERMINATED BY ',' OPTIONALLY ENCLOSED BY '\"' ESCAPED BY '\\\\' "
            "LINES TERMINATED BY '\\n' "
            f"({column_sql})"
        )
        result = subprocess.run(
            _mysql_command() + ["--local-infile=1", "-e", statement],
            capture_output=True, text=True, env=_client_env())
        if result.returncode != 0:
            raise DbioError(f"LOAD DATA gagal ({table}): {result.stderr.strip()}")
    finally:
        if local_tmp:
            Path(local_tmp).unlink(missing_ok=True)
        elif CFG["backend"] == "docker":
            subprocess.run(["docker", "exec", CFG["container"], "rm", "-f", remote],
                           capture_output=True)

def staging_ref(table: str) -> str:
    physical = STAGING_STATE["map"].get(table, table)
    return f"`{STAGING_STATE['schema']}`.`{physical}`"

def staging_table_name(table: str) -> str:
    if STAGING_STATE["owns_schema"]:
        return table
    return f"tmp_{table}_{os.getpid()}"

def staging_schema_exists(name: str) -> bool:
    found = mysql("SELECT COUNT(*) FROM information_schema.SCHEMATA "
                  f"WHERE SCHEMA_NAME={sql_quote(name)}").strip()
    return found == "1"

def prepare_staging(settings: Settings) -> None:
    state = STAGING_STATE
    state["map"] = {}
    target = settings.staging_schema
    if target:
        if not staging_schema_exists(target):
            raise DbioError(
                f"staging schema {target!r} tidak ditemukan atau tidak bisa diakses.\n"
                f"Minta admin: CREATE DATABASE `{target}`; "
                f"lalu beri izin CREATE, DROP, INSERT, SELECT, UPDATE, DELETE "
                f"pada `{target}`.*")
        state.update(schema=target, owns_schema=False)
    else:
        mysql(f"DROP DATABASE IF EXISTS `{STAGING}`; CREATE DATABASE `{STAGING}`;")
        state.update(schema=STAGING, owns_schema=True)

def cleanup_staging() -> None:
    state = STAGING_STATE
    try:
        if state["owns_schema"]:
            mysql(f"DROP DATABASE IF EXISTS `{state['schema']}`;")
        else:
            for physical in state["map"].values():
                mysql(f"DROP TABLE IF EXISTS `{state['schema']}`.`{physical}`;")
    finally:
        state["map"] = {}
        state["schema"] = STAGING
        state["owns_schema"] = True

def load_staging(plans: dict[str, TablePlan], settings: Settings) -> None:
    prepare_staging(settings)
    for table, plan in plans.items():
        STAGING_STATE["map"][table] = staging_table_name(table)
        mysql(f"CREATE TABLE {staging_ref(table)} LIKE `{CFG['schema']}`.`{table}`;")
        rows = plan.insert_rows + plan.update_rows
        if not rows:
            continue
        columns = plan.columns

        if fast_enabled(settings, len(rows)):
            load_fast(table, rows, columns)
            print(f"   staging {table}: {len(rows)} baris (LOAD DATA)")
        else:
            column_sql = ", ".join(f"`{c}`" for c in columns)
            for chunk in chunked(rows, settings.chunk):
                tuples = ["(" + ",".join(sql_literal(row.values[c]) for c in columns) + ")" for row in chunk]
                mysql(f"INSERT INTO {staging_ref(table)} ({column_sql}) VALUES\n" + ",\n".join(tuples) + ";")
            print(f"   staging {table}: {len(rows)} baris (INSERT)")

        staged = int(mysql(f"SELECT COUNT(*) FROM {staging_ref(table)};").strip())
        if staged != len(rows):
            raise DbioError(f"{table}: staging berisi {staged} baris, seharusnya {len(rows)}")

        diffs = compare_rows(
            mysql(f"SELECT * FROM {staging_ref(table)} ORDER BY `{plan.pk}`;"),
            columns, plan.spec, rows, plan.pk)
        if diffs:
            raise DbioError(f"{table}: {diffs} sel berbeda antara CSV dan staging")

def compare_rows(output: str, columns: list[str], spec: dict[str, dict[str, str]],
                 expected_rows: list[Row], pk: str) -> int:
    db_rows = [line.split("\t") for line in output.rstrip("\n").split("\n") if line]
    ordered = sorted(expected_rows, key=lambda r: float(r.values[pk] or 0))
    diffs = 0
    for db_row, row in zip(db_rows, ordered):
        for column, text in zip(columns, db_row):
            got = None if text == "NULL" else text
            want = row.values[column]
            if spec[column]["kind"] in NUMERIC and got is not None and want is not None:
                same = float(got) == float(want)
            else:
                same = got == want
            if not same:
                diffs += 1
                if diffs <= 5:
                    print(f"   beda {column}: csv={want!r} db={got!r}")
    return diffs
