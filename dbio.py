#!/usr/bin/env python3
"""dbio v2.0 - import CSV ke MariaDB dengan aman.

Alur:
    baca config/CLI -> validasi nilai -> cek duplikat -> staging -> verifikasi
    -> guard versi -> cek relasi -> PRATINJAU -> konfirmasi/backup -> terapkan -> verifikasi

Subcommand:
    check     validasi saja (read-only)
    import    tanpa --apply = pratinjau (dry run); dengan --apply = eksekusi
    restore   kembalikan data dari file backup yang dibuat dbio

Contoh:
    dbio check  --map orders.csv=orders --where "orders.csv:status='NEW'"
    dbio import --config ~/Projects/dbio/examples/document-package.json --apply
    dbio restore ~/backups/db/backup_20261205_140000.sql --plan-only
"""

from __future__ import annotations

import argparse
import csv
import io
import json
import os
import re
import subprocess
import sys
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path

VERSION = "2.3.0"

DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
TIME_RE = re.compile(r"^\d{1,3}:\d{2}:\d{2}$")
TIMEDELTA_RE = re.compile(r"^(?:\d+ days? )?(\d{2}:\d{2}:\d{2})$")
INT_RE = re.compile(r"^-?\d+$")
FLOAT_RE = re.compile(r"^-?\d+(\.\d+)?$")
INT_BITS = {"tinyint": 8, "smallint": 16, "mediumint": 24, "int": 32, "bigint": 64}
NUMERIC = set(INT_BITS) | {"double", "float", "decimal"}

STAGING = "tmp_imp"
STAGING_STATE: dict = {"schema": STAGING, "owns_schema": True, "map": {}}
FAST_THRESHOLD = 5000

# Nilai koneksi TIDAK punya default: semuanya datang dari profil/CLI/env.
CFG = {
    "schema": None,
    "backend": None,          # "docker" | "mysql-cli"
    "container": None,
    "host": None,
    "port": None,
    "user": None,
    "password": None,
}

# Aturan normalisasi. Default generik; profil dapat mengubahnya.
RULES = {
    "date_empty": "null",           # "null" | "keep"
    "timedelta_to_time": False,     # True = ubah "0 days HH:MM:SS" jadi jam
    "empty_unique_varchar": "keep", # "null" | "keep"
    "version_pattern": None,        # contoh: "{table}versi"
    "version_column": None,         # override eksplisit dari CLI
}


class DbioError(Exception):
    """Kesalahan yang sudah bisa dijelaskan ke pengguna (tanpa traceback)."""


# --------------------------------------------------------------------------- #
# akses database
# --------------------------------------------------------------------------- #
def _client_env() -> dict[str, str]:
    """Password lewat environment, supaya tidak tampil di daftar proses."""
    env = os.environ.copy()
    if CFG["password"]:
        env["MYSQL_PWD"] = str(CFG["password"])
    return env


def _docker_prefix() -> list[str]:
    if not CFG["container"]:
        raise DbioError("koneksi: container belum diatur (isi profil atau --container)")
    args = ["docker", "exec", "-i"]
    if CFG["password"]:
        args += ["-e", f"MYSQL_PWD={CFG['password']}"]
    args.append(CFG["container"])
    return args


def _dump_command(table: str, where: str) -> list[str]:
    base = _docker_prefix() + ["mysqldump"] if CFG["backend"] == "docker" else ["mysqldump"]
    command = base + [f"-u{CFG['user']}", CFG["schema"], table,
                      "--no-create-info", "--complete-insert", "--skip-add-locks",
                      "--skip-disable-keys", f"--where={where}"]
    if CFG["backend"] != "docker":
        if CFG["host"]:
            command[1:1] = ["-h", str(CFG["host"])]
        if CFG["port"]:
            command[1:1] = ["-P", str(CFG["port"])]
    return command


def _base_client_args() -> list[str]:
    backend = CFG["backend"]
    if backend == "docker":
        return _docker_prefix() + ["mysql"]
    if backend in ("mysql-cli", "cli"):
        args = ["mysql"]
        if CFG["host"]:
            args += ["-h", str(CFG["host"])]
        if CFG["port"]:
            args += ["-P", str(CFG["port"])]
        return args
    raise DbioError("koneksi: backend harus 'docker' atau 'mysql-cli' (atur di profil)")


def _mysql_command(database: str | None = None) -> list[str]:
    if not CFG["user"]:
        raise DbioError("koneksi: user database belum diatur (isi profil atau --user)")
    command = _base_client_args() + [f"-u{CFG['user']}", "-N", "-B"]
    if database:
        command.append(database)
    return command


def mysql(query: str, database: str | None = None) -> str:
    result = subprocess.run(_mysql_command(database) + ["-e", query],
                            capture_output=True, text=True, env=_client_env())
    if result.returncode != 0:
        raise DbioError(result.stderr.strip() or "query gagal")
    return result.stdout


def mysql_apply(statements: list[str]) -> str:
    """Jalankan beberapa statement dalam satu koneksi (dipakai untuk transaksi)."""
    return mysql("\n".join(statements))


def sql_quote(value: str) -> str:
    return "'" + value.replace("\\", "\\\\").replace("'", "''") + "'"


def sql_literal(value: str | None) -> str:
    return "NULL" if value is None else sql_quote(value)


def chunked(items: list, size: int):
    if size <= 0:
        yield items
        return
    for start in range(0, len(items), size):
        yield items[start:start + size]


# --------------------------------------------------------------------------- #
# metadata tabel
# --------------------------------------------------------------------------- #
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


# --------------------------------------------------------------------------- #
# normalisasi nilai
# --------------------------------------------------------------------------- #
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


# --------------------------------------------------------------------------- #
# filter WHERE sederhana
# --------------------------------------------------------------------------- #
TOKEN_RE = re.compile(r"""
    \s*(?:
        (?P<lparen>\() | (?P<rparen>\)) | (?P<comma>,)
      | (?P<op><=|>=|<>|!=|=|<|>)
      | (?P<number>-?\d+(?:\.\d+)?)
      | (?P<string>'(?:[^']|'')*'|"(?:[^"]|"")*")
      | (?P<word>[A-Za-z_][A-Za-z0-9_]*)
    )
""", re.VERBOSE)


class WhereError(Exception):
    pass


def tokenize(expression: str) -> list[tuple[str, str]]:
    tokens, position = [], 0
    while position < len(expression):
        match = TOKEN_RE.match(expression, position)
        if not match:
            if expression[position:].strip() == "":
                break
            raise WhereError(f"karakter tidak dikenal di posisi {position}: {expression[position:position + 12]!r}")
        kind = match.lastgroup
        tokens.append((kind, match.group(kind)))
        position = match.end()
    return tokens


class WhereParser:
    def __init__(self, expression: str, columns: set[str], numeric_columns: set[str]):
        self.tokens = tokenize(expression)
        self.position = 0
        self.columns = columns
        self.numeric = numeric_columns

    def peek(self) -> tuple[str, str] | None:
        return self.tokens[self.position] if self.position < len(self.tokens) else None

    def take(self) -> tuple[str, str]:
        token = self.peek()
        if token is None:
            raise WhereError("ekspresi terpotong")
        self.position += 1
        return token

    def expect_word(self, word: str) -> None:
        token = self.take()
        if token[0] != "word" or token[1].upper() != word:
            raise WhereError(f"diharapkan {word}, ditemukan {token[1]!r}")

    def parse(self):
        node = self.parse_or()
        if self.peek() is not None:
            raise WhereError(f"token berlebih: {self.peek()[1]!r}")
        return node

    def parse_or(self):
        node = self.parse_and()
        while True:
            token = self.peek()
            if token and token[0] == "word" and token[1].upper() == "OR":
                self.take()
                node = ("or", node, self.parse_and())
            else:
                return node

    def parse_and(self):
        node = self.parse_not()
        while True:
            token = self.peek()
            if token and token[0] == "word" and token[1].upper() == "AND":
                self.take()
                node = ("and", node, self.parse_not())
            else:
                return node

    def parse_not(self):
        token = self.peek()
        if token and token[0] == "word" and token[1].upper() == "NOT":
            self.take()
            return ("not", self.parse_not())
        return self.parse_primary()

    def parse_primary(self):
        token = self.peek()
        if token and token[0] == "lparen":
            self.take()
            node = self.parse_or()
            if not self.peek() or self.peek()[0] != "rparen":
                raise WhereError("kurung tutup ')' hilang")
            self.take()
            return node
        return self.parse_comparison()

    def parse_column(self) -> str:
        token = self.take()
        if token[0] != "word":
            raise WhereError(f"diharapkan nama kolom, ditemukan {token[1]!r}")
        column = token[1]
        if column not in self.columns:
            raise WhereError(f"kolom {column!r} tidak ada di tabel")
        return column

    def parse_value(self) -> tuple[str, str]:
        token = self.take()
        if token[0] == "string":
            return "str", token[1][1:-1].replace("''", "'").replace('""', '"')
        if token[0] == "number":
            return "num", token[1]
        raise WhereError(f"nilai tidak valid: {token[1]!r}")

    def parse_comparison(self):
        column = self.parse_column()
        token = self.peek()
        if token is None:
            raise WhereError(f"operator untuk kolom {column!r} tidak ada")

        if token[0] == "op":
            operator = self.take()[1]
            return ("cmp", column, operator, self.parse_value())

        if token[0] == "word":
            keyword = token[1].upper()
            if keyword == "IS":
                self.take()
                negate = False
                if self.peek() and self.peek()[1].upper() == "NOT":
                    self.take()
                    negate = True
                self.expect_word("NULL")
                return ("isnull", column, negate)
            if keyword in ("IN", "NOT"):
                negate = False
                if keyword == "NOT":
                    self.take()
                    self.expect_word("IN")
                    negate = True
                else:
                    self.take()
                if not self.peek() or self.peek()[0] != "lparen":
                    raise WhereError("IN harus diikuti '('")
                self.take()
                values = [self.parse_value()]
                while self.peek() and self.peek()[0] == "comma":
                    self.take()
                    values.append(self.parse_value())
                if not self.peek() or self.peek()[0] != "rparen":
                    raise WhereError("IN harus ditutup ')'")
                self.take()
                return ("in", column, values, negate)
            if keyword == "LIKE":
                self.take()
                return ("like", column, self.parse_value(), False)
            if keyword == "NOT":
                self.take()
                self.expect_word("LIKE")
                return ("like", column, self.parse_value(), True)
        raise WhereError(f"operator tidak dikenal setelah kolom {column!r}")


def like_to_regex(pattern: str) -> re.Pattern:
    regex = "".join(".*" if ch == "%" else "." if ch == "_" else re.escape(ch) for ch in pattern)
    return re.compile("^" + regex + "$", re.IGNORECASE)


def evaluate(node, values: dict[str, str | None], numeric_columns: set[str]) -> bool:
    kind = node[0]
    if kind == "and":
        return evaluate(node[1], values, numeric_columns) and evaluate(node[2], values, numeric_columns)
    if kind == "or":
        return evaluate(node[1], values, numeric_columns) or evaluate(node[2], values, numeric_columns)
    if kind == "not":
        return not evaluate(node[1], values, numeric_columns)
    if kind == "isnull":
        column, negate = node[1], node[2]
        return (values.get(column) is None) != negate
    if kind == "in":
        column, candidates, negate = node[1], node[2], node[3]
        value = values.get(column)
        if value is None:
            return False
        result = any(compare_equal(value, candidate, column in numeric_columns) for candidate in candidates)
        return result != negate
    if kind == "like":
        column, candidate, negate = node[1], node[2], node[3]
        value = values.get(column)
        if value is None:
            return False
        result = bool(like_to_regex(candidate[1]).match(value))
        return result != negate
    if kind == "cmp":
        column, operator, candidate = node[1], node[2], node[3]
        value = values.get(column)
        if value is None:
            return False
        return compare(value, operator, candidate, column in numeric_columns)
    raise WhereError(f"node tidak dikenal: {kind}")


def compare_equal(left: str, candidate: tuple[str, str], numeric: bool) -> bool:
    right = candidate[1]
    if numeric:
        try:
            return float(left) == float(right)
        except ValueError:
            pass
    return left == right


def compare(left: str, operator: str, candidate: tuple[str, str], numeric: bool) -> bool:
    right = candidate[1]
    if numeric:
        try:
            a, b = float(left), float(right)
        except ValueError:
            a = b = None
        if a is not None:
            return {"=": a == b, "!=": a != b, "<>": a != b, ">": a > b,
                    ">=": a >= b, "<": a < b, "<=": a <= b}[operator]
    return {"=": left == right, "!=": left != right, "<>": left != right,
            ">": left > right, ">=": left >= right, "<": left < right,
            "<=": left <= right}[operator]


def build_where(expression: str | None, spec: dict[str, dict[str, str]]):
    if not expression:
        return None
    numeric = {c for c, m in spec.items() if m["kind"] in NUMERIC}
    return WhereParser(expression, set(spec), numeric).parse()


# --------------------------------------------------------------------------- #
# model data
# --------------------------------------------------------------------------- #
@dataclass
class FileSpec:
    path: Path
    table: str
    wheres: list[str] = field(default_factory=list)


@dataclass
class RefSpec:
    child_table: str
    child_column: str
    parent_table: str
    parent_column: str
    mode: str = "fail"


@dataclass
class Row:
    values: dict[str, str | None]
    source: str
    line: int


@dataclass
class Settings:
    schema: str | None = None
    atomic: bool = True
    backup: str = "ask"
    backup_dir: Path = Path("~/backups/db")
    retention_days: int = 60
    guard_version: bool = True
    on_duplicate: str = "fail"
    chunk: int = 0
    confirm: bool = True
    ref_mode: str = "fail"
    fast: str = "auto"
    fast_threshold: int = FAST_THRESHOLD
    staging_schema: str | None = None
    preflight: bool = True
    log_enabled: bool = True
    log_dir: Path = Path("~/.local/state/dbio")
    log_retention_days: int = 30


@dataclass
class TablePlan:
    table: str
    pk: str
    columns: list[str]
    spec: dict[str, dict[str, str]]
    insert_rows: list[Row]
    update_rows: list[Row]
    changed_columns: list[str]
    version_column: str | None
    version_issues: list[tuple[str, str, str]]
    version_checked: int


@dataclass
class RefResult:
    spec: RefSpec
    missing: list[str]


# --------------------------------------------------------------------------- #
# config
# --------------------------------------------------------------------------- #
CONFIG_FIELDS = {"schema", "atomic", "backup", "backup_dir", "retention_days",
                 "guard_version", "on_duplicate", "chunk", "confirm", "files", "refs",
                 "fast", "fast_threshold", "staging_schema", "preflight",
                 "log_enabled", "log_dir", "log_retention_days"}


def load_config(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise DbioError(f"config tidak ditemukan: {path}")
    except json.JSONDecodeError as error:
        raise DbioError(f"config bukan JSON valid: {error}")
    unknown = set(data) - CONFIG_FIELDS
    if unknown:
        raise DbioError(f"field config tidak dikenal: {', '.join(sorted(unknown))}")
    return data


def parse_ref(raw: str, default_mode: str) -> RefSpec:
    if "=" not in raw:
        raise DbioError(f"--ref harus berformat tabel.kolom=tabel.kolom: {raw}")
    child, parent = raw.split("=", 1)
    if "." not in child or "." not in parent:
        raise DbioError(f"--ref harus berformat tabel.kolom=tabel.kolom: {raw}")
    child_table, child_column = child.split(".", 1)
    parent_table, parent_column = parent.split(".", 1)
    return RefSpec(child_table.strip(), child_column.strip(),
                   parent_table.strip(), parent_column.strip(), default_mode)


# --------------------------------------------------------------------------- #
# baca CSV
# --------------------------------------------------------------------------- #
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


# --------------------------------------------------------------------------- #
# cek duplikat dalam batch
# --------------------------------------------------------------------------- #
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


# --------------------------------------------------------------------------- #
# cek konflik & versi terhadap database
# --------------------------------------------------------------------------- #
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


# --------------------------------------------------------------------------- #
# cek relasi manual
# --------------------------------------------------------------------------- #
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


# --------------------------------------------------------------------------- #
# staging
# --------------------------------------------------------------------------- #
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


# --------------------------------------------------------------------------- #
# pratinjau
# --------------------------------------------------------------------------- #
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


# --------------------------------------------------------------------------- #
# backup & restore
# --------------------------------------------------------------------------- #
def backup_rows(plans: dict[str, TablePlan], settings: Settings) -> Path | None:
    updates = {t: p for t, p in plans.items() if p.update_rows}
    if not updates:
        return None

    settings.backup_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    sql_path = settings.backup_dir / f"backup_{stamp}.sql"
    manifest_path = settings.backup_dir / f"backup_{stamp}.json"

    manifest = {
        "version": 1,
        "created": datetime.now().isoformat(timespec="seconds"),
        "schema": CFG["schema"],
        "retention_days": settings.retention_days,
        "tables": [],
    }

    with sql_path.open("w", encoding="utf-8") as sql_file:
        for table, plan in updates.items():
            ids = [str(row.values[plan.pk]) for row in plan.update_rows]
            where = f"`{plan.pk}` IN ({','.join(sql_quote(i) for i in ids)})"
            command = _dump_command(table, where)
            result = subprocess.run(command, capture_output=True, text=True, env=_client_env())
            if result.returncode != 0:
                sql_path.unlink(missing_ok=True)
                raise DbioError(f"backup gagal untuk {table}: {result.stderr.strip()}")
            sql_file.write(result.stdout)

            versi_map = {}
            if plan.version_column:
                position = plan.columns.index(plan.version_column)
                versi_map = {str(row.values[plan.pk]): row.values[plan.version_column]
                             for row in plan.update_rows}
            manifest["tables"].append({
                "table": table,
                "pk": plan.pk,
                "ids": ids,
                "versi_column": plan.version_column,
                "versi": versi_map,
            })

    manifest_path.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    prune_backups(settings.backup_dir, settings.retention_days)
    return sql_path


def prune_backups(directory: Path, retention_days: int) -> None:
    if retention_days <= 0:
        return
    batas = datetime.now() - timedelta(days=retention_days)
    for manifest in directory.glob("backup_*.json"):
        try:
            created = datetime.fromisoformat(json.loads(manifest.read_text())["created"])
        except (KeyError, ValueError, json.JSONDecodeError):
            continue
        if created < batas:
            manifest.unlink(missing_ok=True)
            manifest.with_suffix(".sql").unlink(missing_ok=True)


def restore_plan(sql_path: Path) -> tuple[dict, dict, list[str]]:
    manifest_path = sql_path.with_suffix(".json")
    if not manifest_path.exists():
        raise DbioError(f"manifest backup tidak ditemukan: {manifest_path.name}")
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))

    lines = []
    warnings = []
    existing = {}
    for entry in manifest["tables"]:
        table, pk, ids = entry["table"], entry["pk"], entry["ids"]
        out = mysql(f"SELECT `{pk}` FROM {CFG['schema']}.{table} "
                    f"WHERE `{pk}` IN ({','.join(sql_quote(i) for i in ids)})")
        current = {x for x in out.split() if x}
        existing[table] = current
        overwrite = len(current)
        lines.append(f"  {table}: {overwrite} baris akan MENIMPA, {len(ids) - overwrite} baris baru")

        versi_column = entry.get("versi_column")
        versi_backup = entry.get("versi") or {}
        if versi_column and overwrite:
            out = mysql(f"SELECT `{pk}`, `{versi_column}` FROM {CFG['schema']}.{table} "
                        f"WHERE `{pk}` IN ({','.join(sql_quote(i) for i in ids)})")
            turun = 0
            for line in out.rstrip("\n").split("\n"):
                if not line:
                    continue
                current_id, current_version = line.split("\t")
                backup_version = versi_backup.get(current_id)
                try:
                    if backup_version is not None and int(backup_version) < int(current_version):
                        turun += 1
                except ValueError:
                    continue
            if turun:
                warnings.append(f"{table}: {turun} baris akan TURUN versi ({versi_column})")
    return manifest, existing, lines + [""] + [f"  PERINGATAN: {w}" for w in warnings]


RESTORE_NOISE_RE = re.compile(
    r"^/\*!40000 ALTER TABLE .* (?:DISABLE|ENABLE) KEYS \*/;\s*$"
    r"|^LOCK TABLES .*;$"
    r"|^UNLOCK TABLES;$",
    re.MULTILINE)


def sanitize_backup_script(script: str) -> str:
    """Buang statement yang butuh izin tambahan (ALTER/LOCK) saat restore."""
    return RESTORE_NOISE_RE.sub("", script)


def cmd_restore(args) -> int:
    sql_path = args.file.expanduser()
    if not sql_path.exists():
        raise DbioError(f"file backup tidak ditemukan: {sql_path}")

    manifest, _existing, lines = restore_plan(sql_path)
    AUDIT["restore"] = {"file": sql_path.name,
                        "tables": [entry["table"] for entry in manifest["tables"]]}
    print(f"\nRESTORE: {sql_path.name}  (dibuat {manifest.get('created')})")
    print("Rencana perubahan")
    for line in lines:
        print(line)

    if getattr(args, "preflight", True):
        check_restore_privileges(manifest)

    if args.plan_only:
        print("\n(plan-only: tidak ada yang diubah)")
        return 0

    if not args.yes:
        if not sys.stdin.isatty():
            print("\nDibatalkan: mode non-interaktif membutuhkan --yes.")
            return 1
        if input("\nLanjutkan restore? [y/N]: ").strip().lower() not in ("y", "yes"):
            print("Dibatalkan.")
            return 1

    with sql_path.open("r", encoding="utf-8") as handle:
        script = sanitize_backup_script(handle.read())

    # Hapus dulu PK yang akan dipulihkan, lalu jalankan INSERT dari backup.
    # Semua dalam satu transaksi agar gagal di tengah tidak menyisakan data separuh.
    prologue = ["SET autocommit=0;"]
    for entry in manifest["tables"]:
        ids = ",".join(sql_quote(i) for i in entry["ids"])
        if ids:
            prologue.append(f"DELETE FROM `{CFG['schema']}`.`{entry['table']}` "
                            f"WHERE `{entry['pk']}` IN ({ids});")
    epilogue = ["COMMIT;"]

    result = subprocess.run(_mysql_command(CFG["schema"]),
                            input="\n".join(prologue) + "\n" + script + "\n" + "\n".join(epilogue),
                            capture_output=True, text=True)
    if result.returncode != 0:
        raise DbioError(f"restore gagal (transaksi dibatalkan): {result.stderr.strip()}")
    print(f"\nRestore selesai dari {sql_path.name}")
    return 0


# --------------------------------------------------------------------------- #
# audit log
# --------------------------------------------------------------------------- #
AUDIT: dict = {}
AUDIT_STARTED: datetime | None = None


def sanitize_argv(argv: list[str]) -> list[str]:
    """Samarkan nilai password pada argumen sebelum ditulis ke log."""
    hasil: list[str] = []
    mask = False
    for item in argv:
        if mask:
            hasil.append("***")
            mask = False
            continue
        if item == "--password":
            hasil.append(item)
            mask = True
            continue
        if item.startswith("--password="):
            hasil.append("--password=***")
            continue
        hasil.append(item)
    return hasil


def audit_start(args, settings: Settings, profile: dict | None) -> None:
    global AUDIT_STARTED
    AUDIT.clear()
    AUDIT_STARTED = datetime.now()
    AUDIT.update({
        "version": VERSION,
        "started": AUDIT_STARTED.isoformat(timespec="seconds"),
        "command": args.command,
        "argv": sanitize_argv(sys.argv[1:]),
        "profile": (profile or {}).get("_name"),
        "connection": {
            "backend": CFG["backend"],
            "container": CFG["container"],
            "host": CFG["host"],
            "port": CFG["port"],
            "schema": CFG["schema"],
            "user": CFG["user"],
        },
        "files": [],
        "tables": {},
        "backup": None,
        "restore": None,
        "error": None,
    })


def audit_file(name: str, table: str, rows: int, filtered: int, blank: int) -> None:
    AUDIT.setdefault("files", []).append({
        "file": name, "table": table, "rows": rows,
        "filtered": filtered, "blank": blank,
    })


def audit_plan(table: str, plan: TablePlan) -> None:
    AUDIT.setdefault("tables", {})[table] = {
        "insert": len(plan.insert_rows),
        "update": len(plan.update_rows),
    }


def prune_logs(base: Path, retention_days: int) -> None:
    if retention_days <= 0:
        return
    batas = datetime.now().timestamp() - retention_days * 86400
    pola = [base.glob("dbio-*.log"), (base / "runs").glob("*.jsonl")]
    for daftar in pola:
        for path in daftar:
            try:
                if path.is_file() and path.stat().st_mtime < batas:
                    path.unlink(missing_ok=True)
            except OSError:
                continue


def audit_write(settings: Settings, exit_code: int) -> None:
    """Tulis log; kegagalan menulis log tidak boleh menggagalkan operasi."""
    if not settings.log_enabled or AUDIT_STARTED is None:
        return
    try:
        base = Path(settings.log_dir).expanduser()
        runs = base / "runs"
        runs.mkdir(parents=True, exist_ok=True)

        selesai = datetime.now()
        AUDIT["finished"] = selesai.isoformat(timespec="seconds")
        AUDIT["duration_ms"] = int((selesai - AUDIT_STARTED).total_seconds() * 1000)
        AUDIT["exit_code"] = exit_code

        nama = f"{selesai.strftime('%Y%m%d_%H%M%S')}_{os.getpid()}.jsonl"
        (runs / nama).write_text(json.dumps(AUDIT, ensure_ascii=False) + "\n", encoding="utf-8")

        tabel = ", ".join(
            f"{name}:+{info['insert']}/~{info['update']}"
            for name, info in (AUDIT.get("tables") or {}).items())
        status = "OK" if exit_code == 0 else f"GAGAL({exit_code})"
        baris = (f"[{AUDIT['started']}] {AUDIT['command']} "
                 f"{AUDIT['connection'].get('schema') or '-'} {tabel} - {status} "
                 f"({AUDIT['duration_ms']} ms)\n")
        if AUDIT.get("error"):
            baris += f"    error: {str(AUDIT['error']).splitlines()[0]}\n"
        harian = base / f"dbio-{selesai.strftime('%Y-%m-%d')}.log"
        with harian.open("a", encoding="utf-8") as handle:
            handle.write(baris)

        prune_logs(base, settings.log_retention_days)
    except (OSError, ValueError):
        pass


# --------------------------------------------------------------------------- #
# preflight izin
# --------------------------------------------------------------------------- #
GRANT_RE = re.compile(r"^GRANT\s+(.+?)\s+ON\s+(.+?)\s+TO\s+", re.IGNORECASE)
GRANT_DB_RE = re.compile(r"^`([^`]+)`\.\*$")
GRANT_TABLE_RE = re.compile(r"^`([^`]+)`\.`([^`]+)`$")


@dataclass
class Grant:
    privileges: set[str]
    scope: str
    database: str | None = None
    table: str | None = None


def parse_grants(text: str) -> list[Grant]:
    grants: list[Grant] = []
    for raw_line in text.splitlines():
        match = GRANT_RE.match(raw_line.strip())
        if not match:
            continue
        priv_text, object_text = match.group(1), match.group(2)
        privileges = {p.strip().upper() for p in priv_text.split(",") if p.strip()}
        if "ALL PRIVILEGES" in privileges or "ALL" in privileges:
            privileges = {"ALL"}
        object_text = object_text.strip()

        if object_text in ("*.*", "`*`.`*`"):
            grants.append(Grant(privileges, "global"))
            continue

        db_match = GRANT_DB_RE.match(object_text) or re.match(r"^([^.`]+)\.\*$", object_text)
        if db_match:
            grants.append(Grant(privileges, "db", db_match.group(1)))
            continue

        table_match = GRANT_TABLE_RE.match(object_text) or re.match(r"^([^.`]+)\.([^.`]+)$", object_text)
        if table_match:
            grants.append(Grant(privileges, "table", table_match.group(1), table_match.group(2)))
    return grants


def has_privilege(grants: list[Grant], privilege: str, database: str,
                  table: str | None = None) -> bool:
    for grant in grants:
        if "ALL" not in grant.privileges and privilege not in grant.privileges:
            continue
        if grant.scope == "global":
            return True
        if grant.scope == "db" and grant.database == database:
            return True
        if grant.scope == "table" and grant.database == database and (
                table is None or grant.table == table):
            return True
    return False


def account_label() -> str:
    current = mysql("SELECT CURRENT_USER()").strip()
    user, _, host = current.partition("@")
    return f"'{user}'@'{host}'"


def check_privileges(settings: Settings, plans: dict[str, TablePlan]) -> None:
    """Pastikan izin staging dan tabel target cukup, sebelum menulis apa pun."""
    if not settings.preflight:
        return
    try:
        grants = parse_grants(mysql("SHOW GRANTS FOR CURRENT_USER()"))
    except DbioError:
        print("   peringatan: SHOW GRANTS gagal dibaca; preflight dilewati")
        return
    if not grants:
        print("   peringatan: format SHOW GRANTS tidak dikenali; preflight dilewati")
        return

    staging = settings.staging_schema or STAGING
    if settings.staging_schema and not staging_schema_exists(staging):
        raise DbioError(
            f"staging schema {staging!r} tidak ditemukan atau tidak bisa diakses.\n"
            f"Minta admin: CREATE DATABASE `{staging}`; "
            f"lalu beri izin CREATE, DROP, INSERT, SELECT, UPDATE, DELETE pada `{staging}`.*")
    needed = ["CREATE", "DROP", "INSERT", "SELECT", "UPDATE", "DELETE"]
    missing_staging = [p for p in needed if not has_privilege(grants, p, staging)]

    missing_target: dict[str, list[str]] = {}
    for table, plan in plans.items():
        need = ["SELECT"]
        if plan.insert_rows:
            need.append("INSERT")
        if plan.update_rows:
            need.append("UPDATE")
        missing = [p for p in need if not has_privilege(grants, p, CFG["schema"], table)]
        if missing:
            missing_target[table] = missing

    if not missing_staging and not missing_target:
        return

    account = account_label()
    lines = ["izin database kurang untuk menjalankan import."]
    if missing_staging:
        lines.append(f"  staging `{staging}`: butuh {', '.join(missing_staging)}")
        lines.append(f"    GRANT {', '.join(missing_staging)} ON `{staging}`.* TO {account};")
    for table, missing in missing_target.items():
        lines.append(f"  tabel `{CFG['schema']}`.`{table}`: butuh {', '.join(missing)}")
        lines.append(f"    GRANT {', '.join(missing)} ON `{CFG['schema']}`.`{table}` TO {account};")
    lines.append("Alternatif: minta admin menyiapkan schema staging, lalu pakai --staging-schema.")
    raise DbioError("\n".join(lines))


def check_restore_privileges(manifest: dict) -> None:
    try:
        grants = parse_grants(mysql("SHOW GRANTS FOR CURRENT_USER()"))
    except DbioError:
        return
    if not grants:
        return
    account = account_label()
    lines = []
    for entry in manifest["tables"]:
        table = entry["table"]
        need = ["SELECT", "INSERT", "DELETE"]
        missing = [p for p in need if not has_privilege(grants, p, CFG["schema"], table)]
        if missing:
            lines.append(f"  tabel `{CFG['schema']}`.`{table}`: butuh {', '.join(missing)}")
            lines.append(f"    GRANT {', '.join(missing)} ON `{CFG['schema']}`.`{table}` TO {account};")
    if lines:
        raise DbioError("izin database kurang untuk restore.\n" + "\n".join(lines))


# --------------------------------------------------------------------------- #
# apply
# --------------------------------------------------------------------------- #
def build_apply_statements(plans: dict[str, TablePlan]) -> list[str]:
    statements = []
    for table, plan in plans.items():
        if not (plan.insert_rows or plan.update_rows):
            continue
        columns = plan.columns
        if plan.update_rows:
            set_clause = ", ".join(f"d.`{c}` = s.`{c}`" for c in columns if c != plan.pk)
            statements.append(
                f"UPDATE `{CFG['schema']}`.`{table}` AS d JOIN {staging_ref(table)} AS s "
                f"ON d.`{plan.pk}` = s.`{plan.pk}` SET {set_clause};")
        if plan.insert_rows:
            statements.append(
                f"INSERT INTO `{CFG['schema']}`.`{table}` SELECT s.* FROM {staging_ref(table)} AS s "
                f"LEFT JOIN {CFG['schema']}.{table} AS d ON d.`{plan.pk}` = s.`{plan.pk}` "
                f"WHERE d.`{plan.pk}` IS NULL;")
    return statements


def cmd_import(args, file_specs: list[FileSpec], settings: Settings,
               refs: list[RefSpec]) -> int:
    if args.plan_only and args.apply:
        raise DbioError("--plan-only dan --apply tidak bisa dipakai bersamaan")
    plans: dict[str, TablePlan] = {}
    imported_rows: dict[str, list[Row]] = {}
    notes: dict[str, dict[str, str]] = {}
    total_rows = 0

    # 1. baca & normalisasi
    by_table: dict[str, list[FileSpec]] = {}
    for file_spec in file_specs:
        by_table.setdefault(file_spec.table, []).append(file_spec)

    for table, specs_for_table in by_table.items():
        spec = load_spec(table)
        indexes = load_unique_indexes(table)
        single_unique = {c[0] for c in indexes.values() if len(c) == 1}
        rows: list[Row] = []
        columns_ref: list[str] = []
        for file_spec in specs_for_table:
            columns, prepared, skipped_filter, blank, file_notes = load_rows(file_spec, spec, single_unique)
            columns_ref = columns
            rows.extend(prepared)
            total_rows += len(prepared) + skipped_filter
            info = [f"{len(prepared)} baris"]
            if skipped_filter:
                info.append(f"{skipped_filter} dilewati filter")
            if blank:
                info.append(f"{blank} baris kosong")
            print(f"{file_spec.path.name} -> {table}: {', '.join(info)}")
            audit_file(file_spec.path.name, table, len(prepared), skipped_filter, blank)
            notes[table] = file_notes

        # 2. duplikat dalam batch
        duplicates = find_duplicates(rows, indexes)
        if duplicates:
            if settings.on_duplicate == "fail":
                raise DbioError(
                    f"{table}: {len(duplicates)} duplikat dalam batch "
                    f"(gunakan --on-duplicate=skip untuk melewati)\n" + describe_duplicates(duplicates))
            remove: set[int] = set()
            for _name, _cols, _key, members in duplicates:
                for member in members[1:]:
                    remove.add(id(member))
            rows = [row for row in rows if id(row) not in remove]
            print(f"   {table}: {len(remove)} baris duplikat dilewati (--on-duplicate=skip)")

        imported_rows[table] = rows
        plans[table] = build_table_plan(table, rows, columns_ref, settings)
        audit_plan(table, plans[table])

    # 3. cek relasi
    ref_results = check_refs(refs, plans, imported_rows)

    # 4. preflight izin + staging + verifikasi
    check_privileges(settings, plans)
    load_staging(plans, settings)

    # 5. pratinjau
    print_plan(plans, ref_results, settings, total_rows)

    problems = blocking_issues(plans, ref_results, settings, args.force_versi)
    if problems:
        for problem in problems:
            print(f"  BLOKIR: {problem}")
        print("\nImport dibatalkan karena masalah di atas. "
              "Perbaiki data atau gunakan --force-versi / --ref-mode=warn.")
        return 1

    if not args.apply or args.plan_only:
        print("(pratinjau saja: tabel asli tidak diubah. Tambahkan --apply untuk eksekusi)")
        return 0

    has_updates = any(plan.update_rows for plan in plans.values())

    # 6. konfirmasi + backup
    do_backup = False
    if settings.confirm and not args.yes:
        if not sys.stdin.isatty():
            print("\nDibatalkan: mode non-interaktif membutuhkan --yes.")
            return 1
        pilihan = "[b]ackup lalu lanjut / [l]anjut tanpa backup / [x] batal" if has_updates \
            else "[l]anjut / [x] batal"
        while True:
            jawab = input(f"\nPilihan: {pilihan}: ").strip().lower()
            if jawab in ("x", "batal", ""):
                print("Dibatalkan.")
                return 1
            if jawab in ("l", "lanjut"):
                break
            if jawab in ("b", "backup") and has_updates:
                do_backup = True
                break
    else:
        do_backup = settings.backup == "always" and has_updates

    if do_backup:
        path = backup_rows(plans, settings)
        if path:
            AUDIT["backup"] = str(path)
        print(f"\nBackup dibuat: {path}" if path else "\nTidak ada baris yang perlu dibackup.")
    elif has_updates:
        print("\nBackup dilewati.")

    # 7. terapkan
    print("\n-- menerapkan --")
    statements = build_apply_statements(plans)
    if settings.atomic:
        mysql_apply(["START TRANSACTION;"] + statements + ["COMMIT;"])
    else:
        for statement in statements:
            mysql_apply(["START TRANSACTION;", statement, "COMMIT;"])

    # 8. verifikasi akhir
    print("\n-- verifikasi akhir --")
    ok = True
    for table, plan in plans.items():
        rows = plan.insert_rows + plan.update_rows
        ids = [str(row.values[plan.pk]) for row in rows]
        if not ids:
            print(f"{table}: tidak ada baris")
            continue
        quoted = ",".join(sql_quote(i) for i in ids)
        count = int(mysql(f"SELECT COUNT(*) FROM {CFG['schema']}.{table} "
                          f"WHERE `{plan.pk}` IN ({quoted});").strip())
        diffs = compare_rows(
            mysql(f"SELECT * FROM {CFG['schema']}.{table} WHERE `{plan.pk}` IN ({quoted}) "
                  f"ORDER BY `{plan.pk}`;"),
            plan.columns, plan.spec, rows, plan.pk)
        print(f"{table}: {count}/{len(ids)} baris ada | sel berbeda: {diffs}")
        ok = ok and count == len(ids) and diffs == 0

    print("\nHASIL:", "SUKSES" if ok else "ADA MASALAH")
    return 0 if ok else 1


# --------------------------------------------------------------------------- #
# check
# --------------------------------------------------------------------------- #
def cmd_check(args, file_specs: list[FileSpec], settings: Settings, refs: list[RefSpec]) -> int:
    status = 0
    by_table: dict[str, list[FileSpec]] = {}
    for file_spec in file_specs:
        by_table.setdefault(file_spec.table, []).append(file_spec)

    plans: dict[str, TablePlan] = {}
    imported_rows: dict[str, list[Row]] = {}

    for table, specs_for_table in by_table.items():
        print(f"\nTabel {table}")
        spec = load_spec(table)
        indexes = load_unique_indexes(table)
        single_unique = {c[0] for c in indexes.values() if len(c) == 1}
        rows: list[Row] = []
        columns_ref: list[str] = []
        for file_spec in specs_for_table:
            columns, prepared, skipped_filter, blank, file_notes = load_rows(file_spec, spec, single_unique)
            columns_ref = columns
            rows.extend(prepared)
            info = [f"{len(prepared)} baris"]
            if skipped_filter:
                info.append(f"{skipped_filter} dilewati filter")
            if blank:
                info.append(f"{blank} baris kosong")
            print(f"  {file_spec.path.name}: {', '.join(info)}")
            audit_file(file_spec.path.name, table, len(prepared), skipped_filter, blank)
            for column, note in file_notes.items():
                print(f"    normalisasi {column}: {note}")

        duplicates = find_duplicates(rows, indexes)
        if duplicates:
            status = 1
            print(f"  DUPLIKAT dalam batch: {len(duplicates)}")
            print(describe_duplicates(duplicates))
        else:
            print("  duplikat dalam batch: tidak ada")

        plan = build_table_plan(table, rows, columns_ref, settings)
        plans[table] = plan
        audit_plan(table, plan)
        imported_rows[table] = rows
        print(f"  status: {len(plan.insert_rows)} INSERT, {len(plan.update_rows)} UPDATE")
        if plan.version_column:
            if plan.version_issues:
                status = 1
                print(f"  guard versi: {len(plan.version_issues)} baris versi CSV < DB")
                for pk_value, csv_version, db_version in plan.version_issues[:5]:
                    print(f"    {plan.pk}={pk_value}: CSV {csv_version} < DB {db_version}")
            else:
                print(f"  guard versi: OK ({plan.version_checked} baris dibandingkan)")

    if refs:
        print("\nCek relasi")
        for result in check_refs(refs, plans, imported_rows):
            if result.missing:
                status = 1
                print(f"  {result.spec.child_table}.{result.spec.child_column} -> "
                      f"{result.spec.parent_table}.{result.spec.parent_column}: "
                      f"{len(result.missing)} yatim ({', '.join(result.missing[:5])})")
            else:
                print(f"  {result.spec.child_table}.{result.spec.child_column} -> "
                      f"{result.spec.parent_table}.{result.spec.parent_column}: OK")

    print(f"\nHasil check: {'ADA TEMUAN' if status else 'BERSIH'}")
    return status


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #
def build_file_specs(args) -> list[FileSpec]:
    specs: list[FileSpec] = []
    seen: dict[str, FileSpec] = {}
    for item in args.map or []:
        if "=" not in item:
            raise DbioError(f"--map harus berformat FILE=TABEL: {item}")
        filename, table = item.rsplit("=", 1)
        path = Path(filename).expanduser().resolve()
        if path.as_posix() in seen:
            raise DbioError(f"file disebut dua kali: {path}")
        file_spec = FileSpec(path, table.strip())
        seen[path.as_posix()] = file_spec
        specs.append(file_spec)
    return specs


def attach_wheres(file_specs: list[FileSpec], args) -> None:
    by_name = {spec.path.name: spec for spec in file_specs}
    used_where: set[str] = set()
    used_filter: set[str] = set()
    sources = (("--where", args.where or [], used_where, used_filter),
               ("--filter", args.filter or [], used_filter, used_where))
    for flag, values, own, other in sources:
        for item in values:
            if ":" not in item:
                raise DbioError(f"{flag} harus berformat FILE:KOLOM=NILAI atau FILE:EKSPRESI: {item}")
            filename, expression = item.split(":", 1)
            name = Path(filename).name
            if name not in by_name:
                raise DbioError(f"{flag}: file {name} tidak ada di --map/config")
            if name in other:
                raise DbioError(f"{name}: --filter dan --where tidak boleh dipakai bersamaan")
            own.add(name)
            by_name[name].wheres.append(expression)


DEFAULT_APP_CONFIG = Path("~/.config/dbio/config.json")
ENV_MAP = {
    "DB_BACKEND": "backend", "DB_CONTAINER": "container", "DB_HOST": "host",
    "DB_PORT": "port", "DB_USER": "user", "DB_PASSWORD": "password",
    "DB_SCHEMA": "schema",
}


def load_app_config(args) -> dict:
    """Baca config aplikasi + profil. Tidak ada kredensial bawaan di kode."""
    env_path = os.environ.get("DBIO_CONFIG")
    path = Path(env_path).expanduser() if env_path else DEFAULT_APP_CONFIG.expanduser()
    data: dict = {}
    if path.exists():
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except json.JSONDecodeError as error:
            raise DbioError(f"config aplikasi bukan JSON valid: {path}: {error}")

    name = getattr(args, "profile", None) or os.environ.get("DBIO_PROFILE") or data.get("default_profile")
    if not name:
        return {}

    candidates = []
    profiles_dir = data.get("profiles_dir")
    if profiles_dir:
        base = Path(profiles_dir).expanduser()
        if not base.is_absolute():
            base = path.parent / base
        candidates.append(base / f"{name}.json")
    candidates.append(path.parent / "profiles" / f"{name}.json")
    candidates.append(Path(__file__).resolve().parent / "profiles" / f"{name}.json")

    unik = []
    for candidate in candidates:
        if str(candidate) not in [str(x) for x in unik]:
            unik.append(candidate)
    for candidate in unik:
        if candidate.exists():
            try:
                profile = json.loads(candidate.read_text(encoding="utf-8"))
            except json.JSONDecodeError as error:
                raise DbioError(f"profil bukan JSON valid: {candidate}: {error}")
            profile["_name"] = name
            profile["_path"] = str(candidate)
            return profile
    dicari = ", ".join(str(c) for c in unik)
    raise DbioError(f"profil {name!r} tidak ditemukan (dicari: {dicari})")


def apply_profile(profile: dict) -> dict:
    """Terapkan koneksi/schema/aturan dari profil; kembalikan default perilaku."""
    connection = profile.get("connection") or {}
    for key in ("backend", "container", "host", "port", "user", "password"):
        if connection.get(key) is not None:
            CFG[key] = connection[key]
    if profile.get("schema"):
        CFG["schema"] = profile["schema"]

    normalize = profile.get("normalize") or {}
    for key in ("date_empty", "timedelta_to_time", "empty_unique_varchar"):
        if key in normalize:
            RULES[key] = normalize[key]
    version = profile.get("version") or {}
    if "pattern" in version:
        RULES["version_pattern"] = version["pattern"]
    if "column" in version:
        RULES["version_column"] = version["column"]

    defaults = dict(profile.get("defaults") or {})
    for key in ("log_enabled", "log_dir", "log_retention_days"):
        if key in profile:
            defaults[key] = profile[key]
    if profile.get("staging_schema"):
        defaults["staging_schema"] = profile["staging_schema"]
    if "preflight" in profile:
        defaults["preflight"] = profile["preflight"]
    return defaults


def apply_environment() -> None:
    for env_name, key in ENV_MAP.items():
        value = os.environ.get(env_name)
        if value:
            CFG[key] = int(value) if key == "port" else value


def validate_connection() -> None:
    if not CFG["schema"]:
        raise DbioError("schema belum diatur: isi profil, --schema, atau DB_SCHEMA")
    if not CFG["backend"]:
        raise DbioError("backend belum diatur: isi profil (connection.backend) atau --backend")
    if not CFG["user"]:
        raise DbioError("user database belum diatur: isi profil atau --user")
    if CFG["backend"] == "docker" and not CFG["container"]:
        raise DbioError("container belum diatur untuk backend docker: isi profil atau --container")
    if CFG["backend"] in ("mysql-cli", "cli") and not CFG["host"]:
        raise DbioError("host belum diatur untuk backend mysql-cli: isi profil atau --host")


def merge_settings(args, config: dict, profile_defaults: dict) -> Settings:
    settings = Settings()
    for key, value in (profile_defaults or {}).items():
        if hasattr(settings, key) and value is not None:
            setattr(settings, key, value)
    if "schema" in config:
        settings.schema = config["schema"]
    if "atomic" in config:
        settings.atomic = bool(config["atomic"])
    if "backup" in config:
        settings.backup = config["backup"]
    if "backup_dir" in config:
        settings.backup_dir = Path(config["backup_dir"]).expanduser()
    if "retention_days" in config:
        settings.retention_days = int(config["retention_days"])
    if "guard_version" in config:
        settings.guard_version = bool(config["guard_version"])
    if "on_duplicate" in config:
        settings.on_duplicate = config["on_duplicate"]
    if "chunk" in config:
        settings.chunk = int(config["chunk"])
    if "confirm" in config:
        settings.confirm = bool(config["confirm"])
    if "fast" in config:
        settings.fast = config["fast"]
    if "fast_threshold" in config:
        settings.fast_threshold = int(config["fast_threshold"])
    if "staging_schema" in config:
        settings.staging_schema = config["staging_schema"]
    if "preflight" in config:
        settings.preflight = bool(config["preflight"])
    if "log_enabled" in config:
        settings.log_enabled = bool(config["log_enabled"])
    if "log_dir" in config:
        settings.log_dir = Path(config["log_dir"]).expanduser()
    if "log_retention_days" in config:
        settings.log_retention_days = int(config["log_retention_days"])

    if args.schema is not None:
        settings.schema = args.schema
    if args.atomic is not None:
        settings.atomic = args.atomic
    if args.backup_mode is not None:
        settings.backup = args.backup_mode
    if args.backup_dir is not None:
        settings.backup_dir = Path(args.backup_dir).expanduser()
    if args.retention_days is not None:
        settings.retention_days = args.retention_days
    if args.guard_version is not None:
        settings.guard_version = args.guard_version
    if args.on_duplicate is not None:
        settings.on_duplicate = args.on_duplicate
    if args.chunk is not None:
        settings.chunk = args.chunk
    if args.no_confirm:
        settings.confirm = False
    if args.ref_mode is not None:
        settings.ref_mode = args.ref_mode
    if args.fast_mode is not None:
        settings.fast = args.fast_mode
    if args.fast_threshold is not None:
        settings.fast_threshold = args.fast_threshold
    if args.staging_schema:
        settings.staging_schema = args.staging_schema
    if args.preflight is not None:
        settings.preflight = args.preflight
    if args.log_dir:
        settings.log_dir = Path(args.log_dir).expanduser()
    if args.log_enabled is not None:
        settings.log_enabled = args.log_enabled
    if args.log_retention_days is not None:
        settings.log_retention_days = args.log_retention_days

    if settings.backup not in ("ask", "always", "never"):
        raise DbioError(f"backup harus ask/always/never, bukan {settings.backup!r}")
    if settings.on_duplicate not in ("fail", "skip"):
        raise DbioError(f"on_duplicate harus fail/skip, bukan {settings.on_duplicate!r}")
    if settings.fast not in ("auto", "always", "never"):
        raise DbioError(f"fast harus auto/always/never, bukan {settings.fast!r}")
    if settings.fast_threshold < 0:
        raise DbioError("fast_threshold tidak boleh negatif")
    if settings.log_retention_days < 0:
        raise DbioError("log_retention_days tidak boleh negatif")
    settings.log_dir = Path(settings.log_dir).expanduser()
    if not settings.schema:
        settings.schema = CFG["schema"]
    settings.backup_dir = Path(settings.backup_dir).expanduser()
    return settings


def settings_for_logging(args, profile_defaults: dict) -> Settings:
    """Settings minimal untuk perintah restore (tanpa job config)."""
    settings = Settings()
    for key, value in (profile_defaults or {}).items():
        if hasattr(settings, key) and value is not None:
            setattr(settings, key, value)
    if getattr(args, "log_dir", None):
        settings.log_dir = Path(args.log_dir).expanduser()
    if getattr(args, "log_enabled", None) is not None:
        settings.log_enabled = args.log_enabled
    if getattr(args, "log_retention_days", None) is not None:
        settings.log_retention_days = args.log_retention_days
    settings.log_dir = Path(settings.log_dir).expanduser()
    return settings


def load_file_specs_from_config(config: dict, config_dir: Path) -> list[FileSpec]:
    specs = []
    for entry in config.get("files", []):
        if "path" not in entry or "table" not in entry:
            raise DbioError("config files[] butuh 'path' dan 'table'")
        path = Path(entry["path"]).expanduser()
        if not path.is_absolute():
            path = (config_dir / path).resolve()
        wheres = [entry["where"]] if entry.get("where") else []
        specs.append(FileSpec(path, entry["table"], wheres))
    return specs


def load_refs_from_config(config: dict, default_mode: str) -> list[RefSpec]:
    refs = []
    for entry in config.get("refs", []):
        mode = entry.get("mode", default_mode)
        if mode not in ("fail", "warn"):
            raise DbioError(f"refs mode harus fail/warn: {mode}")
        refs.append(parse_ref(f"{entry['child']}={entry['parent']}", mode))
    return refs


def add_common_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--map", action="append", metavar="FILE=TABEL",
                        help="pasangan file CSV dan tabel; boleh diulang")
    parser.add_argument("--where", action="append", metavar="FILE:EKSPRESI",
                        help="filter baris, contoh: orders.csv:status='NEW' AND total>=100")
    parser.add_argument("--filter", action="append", metavar="FILE:EKSPRESI",
                        help="alias lama --where (jangan digabung untuk file yang sama)")
    parser.add_argument("--config", metavar="FILE.json", help="config import (lihat examples/)")
    parser.add_argument("--ref", action="append", metavar="ANAK.KOLOM=INDUK.KOLOM",
                        help="cek relasi manual; boleh diulang")
    parser.add_argument("--profile", default=None,
                        help="nama profil koneksi (dari ~/.config/dbio)")
    parser.add_argument("--backend", choices=["docker", "mysql-cli"], default=None)
    parser.add_argument("--host", default=None)
    parser.add_argument("--port", type=int, default=None)
    parser.add_argument("--version-column", default=None,
                        help="kolom versi eksplisit untuk guard versi")
    parser.add_argument("--schema", default=None)
    parser.add_argument("--container", default=None)
    parser.add_argument("--user", default=None)
    parser.add_argument("--password", default=None)
    parser.add_argument("--atomic", dest="atomic", action="store_true", default=None,
                        help="semua tabel satu transaksi (default)")
    parser.add_argument("--per-table", dest="atomic", action="store_false",
                        help="commit per tabel")
    parser.add_argument("--backup", dest="backup_mode", action="store_const", const="always",
                        help="selalu backup baris yang akan ditimpa")
    parser.add_argument("--no-backup", dest="backup_mode", action="store_const", const="never",
                        help="jangan backup")
    parser.add_argument("--backup-dir", default=None,
                        help="folder backup (default ~/backups/db)")
    parser.add_argument("--retention-days", type=int, default=None,
                        help="umur maksimal file backup (default 60)")
    parser.add_argument("--guard-version", dest="guard_version", action="store_true", default=None)
    parser.add_argument("--no-guard-version", dest="guard_version", action="store_false")
    parser.add_argument("--force-versi", action="store_true",
                        help="lanjut walau versi CSV lebih rendah dari DB")
    parser.add_argument("--on-duplicate", choices=["fail", "skip"], default=None)
    parser.add_argument("--chunk", type=int, default=None, help="baris per INSERT (0 = tanpa chunk)")
    parser.add_argument("--fast", dest="fast_mode", action="store_const", const="always",
                        help="paksa pakai LOAD DATA untuk staging")
    parser.add_argument("--no-fast", dest="fast_mode", action="store_const", const="never",
                        help="paksa pakai INSERT untuk staging")
    parser.add_argument("--fast-threshold", type=int, default=None,
                        help="ambang baris untuk otomatis LOAD DATA (default 5000)")
    parser.add_argument("--ref-mode", choices=["fail", "warn"], default="fail")
    parser.add_argument("--no-confirm", action="store_true", help="jangan minta konfirmasi")
    parser.add_argument("--staging-schema", default=None, metavar="NAMA",
                        help="pakai schema staging yang sudah ada (tanpa CREATE/DROP DATABASE)")
    parser.add_argument("--no-preflight", dest="preflight", action="store_false", default=None,
                        help="lewati pemeriksaan izin sebelum staging")
    parser.add_argument("--log-dir", default=None, metavar="DIR",
                        help="folder log eksekusi (default ~/.local/state/dbio)")
    parser.add_argument("--no-log", dest="log_enabled", action="store_false", default=None,
                        help="jangan tulis log eksekusi")
    parser.add_argument("--log-retention-days", type=int, default=None,
                        help="umur maksimal log (default 30 hari)")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="dbio",
        description=f"dbio {VERSION} - import CSV ke MariaDB dengan aman.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "Contoh:\n"
            "  dbio check  --map customers.csv=customers --profile contoh\n"
            "  dbio import --map orders.csv=orders --where \"orders.csv:status='NEW'\"\n"
            "  dbio import --config examples/job.json --apply\n"
            "  dbio restore ~/backups/db/backup_20261205_140000.sql --plan-only\n"
        ))
    parser.add_argument("--version", action="version", version=f"dbio {VERSION}")
    sub = parser.add_subparsers(dest="command", required=True, metavar="{check,import,restore}")

    check = sub.add_parser("check", help="validasi + deteksi duplikat/versi/relasi (read-only)")
    add_common_arguments(check)

    imp = sub.add_parser("import", help="pratinjau (tanpa --apply) atau eksekusi (--apply)")
    add_common_arguments(imp)
    imp.add_argument("--apply", action="store_true", help="eksekusi ke tabel asli")
    imp.add_argument("--plan-only", action="store_true", help="tampilkan rencana lalu keluar")
    imp.add_argument("--yes", action="store_true", help="lewati konfirmasi (untuk otomasi)")

    restore = sub.add_parser("restore", help="kembalikan data dari file backup dbio")
    restore.add_argument("file", type=Path, help="file .sql hasil backup")
    restore.add_argument("--plan-only", action="store_true", help="tampilkan rencana saja")
    restore.add_argument("--profile", default=None)
    restore.add_argument("--backend", choices=["docker", "mysql-cli"], default=None)
    restore.add_argument("--host", default=None)
    restore.add_argument("--port", type=int, default=None)
    restore.add_argument("--schema", default=None)
    restore.add_argument("--yes", action="store_true", help="lewati konfirmasi")
    restore.add_argument("--no-preflight", dest="preflight", action="store_false", default=True,
                         help="lewati pemeriksaan izin restore")
    restore.add_argument("--log-dir", default=None, metavar="DIR")
    restore.add_argument("--no-log", dest="log_enabled", action="store_false", default=None)
    restore.add_argument("--log-retention-days", type=int, default=None)
    restore.add_argument("--container", default=None)
    restore.add_argument("--user", default=None)
    restore.add_argument("--password", default=None)
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    try:
        profile = load_app_config(args)
        profile_defaults = apply_profile(profile) if profile else {}
        apply_environment()

        if getattr(args, "backend", None):
            CFG["backend"] = args.backend
        if getattr(args, "host", None):
            CFG["host"] = args.host
        if getattr(args, "port", None):
            CFG["port"] = args.port
        if getattr(args, "container", None):
            CFG["container"] = args.container
        if getattr(args, "user", None):
            CFG["user"] = args.user
        if getattr(args, "password", None):
            CFG["password"] = args.password
        if getattr(args, "schema", None):
            CFG["schema"] = args.schema
        if getattr(args, "version_column", None):
            RULES["version_column"] = args.version_column

        if args.command == "restore":
            validate_connection()
            log_settings = settings_for_logging(args, profile_defaults)
            audit_start(args, log_settings, profile)
            exit_code = 1
            try:
                exit_code = cmd_restore(args)
                return exit_code
            except DbioError as error:
                AUDIT["error"] = str(error)
                raise
            finally:
                audit_write(log_settings, exit_code)

        config = {}
        config_dir = Path.cwd()
        if args.config:
            config_path = Path(args.config).expanduser().resolve()
            config = load_config(config_path)
            config_dir = config_path.parent

        settings = merge_settings(args, config, profile_defaults)
        CFG["schema"] = settings.schema
        validate_connection()

        file_specs = build_file_specs(args)
        if config.get("files"):
            file_specs.extend(load_file_specs_from_config(config, config_dir))
        if not file_specs:
            raise DbioError("tidak ada file: gunakan --map atau --config")
        attach_wheres(file_specs, args)

        refs = load_refs_from_config(config, settings.ref_mode)
        refs.extend(parse_ref(raw, settings.ref_mode) for raw in (args.ref or []))

        audit_start(args, settings, profile)
        exit_code = 1
        try:
            if args.command == "check":
                exit_code = cmd_check(args, file_specs, settings, refs)
            else:
                exit_code = cmd_import(args, file_specs, settings, refs)
            return exit_code
        except DbioError as error:
            AUDIT["error"] = str(error)
            raise
        finally:
            try:
                cleanup_staging()
            except DbioError:
                pass
            audit_write(settings, exit_code)
    except DbioError as error:
        print(f"\nGAGAL: {error}")
        return 1
    except KeyboardInterrupt:
        print("\nDibatalkan oleh pengguna.")
        return 1


if __name__ == "__main__":
    sys.exit(main())
