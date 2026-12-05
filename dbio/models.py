"""Model data bersama."""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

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
    fast_threshold: int = 5000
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

@dataclass
class Grant:
    privileges: set[str]
    scope: str
    database: str | None = None
    table: str | None = None
