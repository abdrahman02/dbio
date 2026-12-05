"""Config aplikasi, profil koneksi, dan penggabungan settings."""
from __future__ import annotations

import json
import os
from pathlib import Path

from .connection import CFG
from .errors import DbioError
from .models import FileSpec, RefSpec, Settings
from .normalize import RULES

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
