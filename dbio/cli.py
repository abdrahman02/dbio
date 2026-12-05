"""Antarmuka perintah dbio."""
from __future__ import annotations

import argparse
import subprocess
import sys
from pathlib import Path

from .applier import build_apply_statements
from .audit import AUDIT, audit_file, audit_plan, audit_start, audit_write
from .backup import backup_rows, cmd_restore
from .config import (apply_environment, apply_profile, load_app_config,
                     load_config, load_file_specs_from_config,
                     load_refs_from_config, merge_settings, parse_ref,
                     settings_for_logging, validate_connection)
from .connection import CFG, mysql, mysql_apply, sql_quote
from .duplicates import describe_duplicates, find_duplicates
from .errors import DbioError
from .models import FileSpec, RefSpec, Row, Settings
from .normalize import RULES
from .planner import blocking_issues, build_table_plan, check_refs, print_plan
from .privileges import check_privileges
from .reader import load_rows
from .schema import load_spec, load_unique_indexes
from .staging import cleanup_staging, compare_rows, load_staging
from .version import VERSION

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
