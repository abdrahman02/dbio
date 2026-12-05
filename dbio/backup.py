"""Backup baris yang ditimpa dan restore dari manifest."""
from __future__ import annotations

import json
import re
import subprocess
import sys
from datetime import datetime, timedelta
from pathlib import Path

from .audit import AUDIT
from .connection import (CFG, _client_env, _dump_command, _mysql_command,
                         mysql, sql_quote)
from .errors import DbioError
from .models import Settings, TablePlan
from .privileges import check_restore_privileges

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
