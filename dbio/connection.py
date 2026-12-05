"""Koneksi database: backend docker dan mysql-cli."""
from __future__ import annotations

import os
import subprocess

from .errors import DbioError

CFG = {
    "schema": None,
    "backend": None,          # "docker" | "mysql-cli"
    "container": None,
    "host": None,
    "port": None,
    "user": None,
    "password": None,
}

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
