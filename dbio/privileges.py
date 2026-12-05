"""Pemeriksaan izin database sebelum staging/restore."""
from __future__ import annotations

import re

from .connection import CFG, mysql
from .errors import DbioError
from .models import Grant, Settings, TablePlan
from .staging import STAGING, staging_schema_exists

GRANT_RE = re.compile(r"^GRANT\s+(.+?)\s+ON\s+(.+?)\s+TO\s+", re.IGNORECASE)

GRANT_DB_RE = re.compile(r"^`([^`]+)`\.\*$")

GRANT_TABLE_RE = re.compile(r"^`([^`]+)`\.`([^`]+)`$")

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
