"""Log eksekusi: ringkasan harian dan JSON per run."""
from __future__ import annotations

import json
import os
import sys
from datetime import datetime
from pathlib import Path

from .connection import CFG
from .models import Settings, TablePlan
from .version import VERSION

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
