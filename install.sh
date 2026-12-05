#!/usr/bin/env bash
# Installer dbio tanpa pip/pipx.
#
# Mode sumber (repo di-clone): launcher menunjuk langsung ke folder ini.
# Mode rilis: mengunduh tarball dari GitHub ke ~/.local/share/dbio/<versi>.
#
# Perintah:
#   bash install.sh                 # pasang dari sumber (jika ada) atau rilis terbaru
#   bash install.sh --update        # unduh rilis terbaru dari GitHub
#   bash install.sh --version 2.5.0 # pasang versi tertentu
#   bash install.sh --check         # status instalasi
#   bash install.sh --list          # versi terpasang
#   bash install.sh --use 2.4.0     # pindah versi aktif
#   bash install.sh --with-config   # sekaligus wizard konfigurasi awal
#   bash install.sh --add-profile   # tambah profil baru (tanpa instalasi ulang)
#   bash install.sh --list-profiles # daftar profil
#   bash install.sh --no-config     # tanpa wizard (default)
set -euo pipefail

REPO="abdrahman02/dbio"
REPO_URL="https://github.com/${REPO}.git"
CODELOAD="https://codeload.github.com/${REPO}/tar.gz/refs/tags"

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
DATA_DIR="${HOME}/.local/share/dbio"
BIN_DIR="${HOME}/.local/bin"
LAUNCHER="${BIN_DIR}/dbio"
CONFIG_DIR="${HOME}/.config/dbio"
MARKER="# managed-by: dbio-install"

ACTION="install"
TARGET_VERSION=""
FORCE=0
WITH_CONFIG=0
NO_CONFIG=0
PROFILE_NAME=""
BACKEND=""
CONTAINER=""
HOST=""
PORT=""
SCHEMA=""
DB_USER=""
PASSWORD=""
SET_DEFAULT=""

die() { echo "GAGAL: $*" >&2; exit 1; }
info() { echo "$*"; }

usage() {
  sed -n '2,20p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//'
  exit 0
}

while [ $# -gt 0 ]; do
  case "$1" in
    --check) ACTION="check" ;;
    --list) ACTION="list" ;;
    --update) ACTION="update" ;;
    --use) ACTION="use"; TARGET_VERSION="${2:-}"; shift ;;
    --version) ACTION="version"; TARGET_VERSION="${2:-}"; shift ;;
    --force) FORCE=1 ;;
    --with-config) WITH_CONFIG=1 ;;
    --add-profile) ACTION="add-profile" ;;
    --list-profiles) ACTION="list-profiles" ;;
    --no-config) NO_CONFIG=1 ;;
    --profile-name) PROFILE_NAME="${2:-}"; shift ;;
    --backend) BACKEND="${2:-}"; shift ;;
    --container) CONTAINER="${2:-}"; shift ;;
    --host) HOST="${2:-}"; shift ;;
    --port) PORT="${2:-}"; shift ;;
    --schema) SCHEMA="${2:-}"; shift ;;
    --user) DB_USER="${2:-}"; shift ;;
    --password) PASSWORD="${2:-}"; shift ;;
    --set-default) SET_DEFAULT="${2:-}"; shift ;;
    -h|--help) usage ;;
    *) die "argumen tidak dikenal: $1" ;;
  esac
  shift
done

need_python() {
  command -v python3 >/dev/null 2>&1 || die "python3 tidak ditemukan"
  python3 - <<'PY' || die "butuh Python 3.10+"
import sys
raise SystemExit(0 if sys.version_info >= (3, 10) else 1)
PY
}

write_launcher() {
  local pythonpath="$1"
  mkdir -p "${BIN_DIR}"
  if [ -f "${pythonpath}/dbio/__main__.py" ]; then
    cat > "${LAUNCHER}" <<EOF
#!/usr/bin/env bash
${MARKER}
exec env PYTHONPATH="${pythonpath}\${PYTHONPATH:+:\$PYTHONPATH}" python3 -m dbio "\$@"
EOF
  else
    cat > "${LAUNCHER}" <<EOF
#!/usr/bin/env bash
${MARKER}
exec python3 "${pythonpath}/dbio.py" "\$@"
EOF
  fi
  chmod +x "${LAUNCHER}"
}

launcher_ok() {
  [ -f "${LAUNCHER}" ] && grep -q "managed-by: dbio-install" "${LAUNCHER}"
}

installed_version() {
  if launcher_ok; then
    "${LAUNCHER}" --version 2>/dev/null | awk '{print $2}' || true
  fi
}

is_local_source() {
  [ -f "${ROOT}/dbio/__main__.py" ] || [ -f "${ROOT}/dbio.py" ]
}

latest_tag() {
  if command -v git >/dev/null 2>&1; then
    git ls-remote --tags --refs "${REPO_URL}" 'v*' 2>/dev/null \
      | awk -F/ '{print $NF}' | sed 's/^v//' | sort -V | tail -1
  else
    curl -fsSL "https://api.github.com/repos/${REPO}/releases/latest" 2>/dev/null \
      | grep '"tag_name"' | head -1 | sed -E 's/.*"v?([^"]+)".*/\1/'
  fi
}

download_version() {
  local ver="$1"
  local dest="${DATA_DIR}/${ver}"
  if [ -d "${dest}" ] && [ "${FORCE}" -ne 1 ]; then
    info "Versi ${ver} sudah ada di ${dest}"
  else
    command -v curl >/dev/null 2>&1 || die "curl tidak ditemukan (butuh untuk unduh rilis)"
    command -v tar >/dev/null 2>&1 || die "tar tidak ditemukan"
    local tmp
    tmp="$(mktemp -d)"
    info "Mengunduh ${REPO} v${ver}..."
    curl -fsSL "${CODELOAD}/v${ver}" -o "${tmp}/dbio.tar.gz" \
      || die "gagal mengunduh v${ver} (repo privat? gunakan git clone)"
    tar -xzf "${tmp}/dbio.tar.gz" -C "${tmp}"
    local top
    top="$(find "${tmp}" -maxdepth 1 -mindepth 1 -type d | head -1)"
    [ -n "${top}" ] || die "isi tarball tidak dikenali"
    rm -rf "${dest}"
    mkdir -p "${dest}"
    cp -a "${top}/." "${dest}/"
    rm -rf "${tmp}"
    info "Terpasang di ${dest}"
  fi
  mkdir -p "${DATA_DIR}"
  ln -sfn "${ver}" "${DATA_DIR}/current"
  write_launcher "${DATA_DIR}/current"
  info "Launcher : ${LAUNCHER} -> ${DATA_DIR}/current (v${ver})"
  "${LAUNCHER}" --version
}

install_local() {
  write_launcher "${ROOT}"
  info "Terpasang (mode sumber): ${LAUNCHER} -> ${ROOT}"
  "${LAUNCHER}" --version
}

cmd_check() {
  info "dbio installer check"
  info "  python   : $(python3 --version 2>&1)"
  if launcher_ok; then
    info "  launcher : ${LAUNCHER} (milik dbio-installer)"
    local target
    target="$(grep -o 'PYTHONPATH="[^"]*"' "${LAUNCHER}" | head -1 | cut -d'"' -f2 | sed 's/\${PYTHONPATH.*//')"
    info "  target   : ${target:-$(grep -o '"\/.*\/dbio.py"' "${LAUNCHER}" | head -1 | tr -d '"')}"
    info "  versi    : $(installed_version)"
  elif [ -e "${LAUNCHER}" ]; then
    info "  launcher : ${LAUNCHER} ADA tetapi bukan milik dbio-installer"
  else
    info "  launcher : belum terpasang"
  fi
  local pip_ver
  pip_ver="$(python3 -c "import importlib.metadata as m; print(m.version('dbio-tool'))" 2>/dev/null || true)"
  if [ -n "${pip_ver}" ]; then
    info "  pip      : dbio-tool ${pip_ver} terpasang (hindari launcher ganda)"
  else
    info "  pip      : tidak terpasang"
  fi
  if [ -d "${DATA_DIR}" ]; then
    info "  versi    : $(find "${DATA_DIR}" -maxdepth 1 -mindepth 1 -type d -printf '%f ' 2>/dev/null)"
    [ -L "${DATA_DIR}/current" ] && info "  aktif    : $(basename "$(readlink "${DATA_DIR}/current")")"
  fi
  if [ -f "${CONFIG_DIR}/config.json" ]; then
    info "  config   : ${CONFIG_DIR}/config.json ($(stat -c '%a' "${CONFIG_DIR}/config.json"))"
  else
    info "  config   : belum ada"
  fi
  case ":${PATH}:" in
    *":${BIN_DIR}:"*) info "  PATH     : OK (${BIN_DIR})" ;;
    *) info "  PATH     : ${BIN_DIR} belum ada di PATH" ;;
  esac
}

cmd_list() {
  [ -d "${DATA_DIR}" ] || { info "belum ada versi terpasang"; return 0; }
  local active=""
  [ -L "${DATA_DIR}/current" ] && active="$(basename "$(readlink "${DATA_DIR}/current")")"
  for dir in "${DATA_DIR}"/*; do
    [ -d "${dir}" ] || continue
    local name
    name="$(basename "${dir}")"
    [ "${name}" = "current" ] && continue
    if [ "${name}" = "${active}" ]; then
      info "  * ${name} (aktif)"
    else
      info "    ${name}"
    fi
  done
}

cmd_use() {
  [ -n "${TARGET_VERSION}" ] || die "gunakan --use VERSI"
  [ -d "${DATA_DIR}/${TARGET_VERSION}" ] || die "versi ${TARGET_VERSION} tidak terpasang"
  ln -sfn "${TARGET_VERSION}" "${DATA_DIR}/current"
  write_launcher "${DATA_DIR}/current"
  info "Versi aktif: ${TARGET_VERSION}"
  "${LAUNCHER}" --version
}

cmd_list_profiles() {
  local dir="${CONFIG_DIR}/profiles"
  if [ ! -d "${dir}" ] || [ -z "$(ls -A "${dir}" 2>/dev/null)" ]; then
    info "belum ada profil di ${dir}"
    return 0
  fi
  local default=""
  if [ -f "${CONFIG_DIR}/config.json" ]; then
    default="$(python3 -c "import json,sys; print(json.load(open(sys.argv[1])).get('default_profile',''))" "${CONFIG_DIR}/config.json" 2>/dev/null || true)"
  fi
  for f in "${dir}"/*.json; do
    [ -e "$f" ] || continue
    local name
    name="$(basename "$f" .json)"
    if [ "${name}" = "${default}" ]; then
      info "  * ${name} (default)"
    else
      info "    ${name}"
    fi
  done
}

wizard() {
  if [ "${NO_CONFIG}" -eq 1 ]; then
    info "Konfigurasi dilewati (--no-config)."
    return 0
  fi
  if [ "${ACTION}" != "add-profile" ] && [ "${WITH_CONFIG}" -eq 0 ]; then
    return 0
  fi

  local config_file="${CONFIG_DIR}/config.json"
  if [ "${ACTION}" != "add-profile" ] && [ -f "${config_file}" ] && [ "${FORCE}" -ne 1 ]; then
    info "Config sudah ada: ${config_file}"
    info "Untuk menambah profil baru: install.sh --add-profile"
    return 0
  fi

  if [ -z "${PROFILE_NAME}" ]; then
    if [ -t 0 ]; then
      read -r -p "Nama profil [lokal]: " PROFILE_NAME
    fi
    PROFILE_NAME="${PROFILE_NAME:-lokal}"
  fi
  case "${PROFILE_NAME}" in
    *[!A-Za-z0-9._-]*) die "nama profil hanya boleh huruf, angka, titik, garis bawah, strip" ;;
  esac
  if [ -f "${CONFIG_DIR}/profiles/${PROFILE_NAME}.json" ] && [ "${FORCE}" -ne 1 ]; then
    die "profil '${PROFILE_NAME}' sudah ada; gunakan --force untuk menimpa"
  fi
  if [ -z "${BACKEND}" ]; then
    if [ -t 0 ]; then
      read -r -p "Backend (mysql-cli/docker) [mysql-cli]: " BACKEND
    fi
    BACKEND="${BACKEND:-mysql-cli}"
  fi
  case "${BACKEND}" in
    mysql-cli|docker) ;;
    *) die "backend harus mysql-cli atau docker" ;;
  esac

  if [ "${BACKEND}" = "docker" ]; then
    if [ -z "${CONTAINER}" ] && [ -t 0 ]; then read -r -p "Nama container: " CONTAINER; fi
    [ -n "${CONTAINER}" ] || die "container wajib untuk backend docker"
  else
    if [ -z "${HOST}" ] && [ -t 0 ]; then read -r -p "Host [127.0.0.1]: " HOST; fi
    HOST="${HOST:-127.0.0.1}"
    if [ -z "${PORT}" ] && [ -t 0 ]; then read -r -p "Port [3306]: " PORT; fi
    PORT="${PORT:-3306}"
  fi
  if [ -z "${SCHEMA}" ] && [ -t 0 ]; then read -r -p "Schema: " SCHEMA; fi
  [ -n "${SCHEMA}" ] || die "schema wajib diisi"
  if [ -z "${DB_USER}" ] && [ -t 0 ]; then read -r -p "User database: " DB_USER; fi
  [ -n "${DB_USER}" ] || die "user database wajib diisi"
  if [ -z "${PASSWORD}" ] && [ -t 0 ]; then
    read -r -s -p "Password (kosongkan jika pakai env DB_PASSWORD): " PASSWORD
    echo
  fi
  if [ -z "${SET_DEFAULT}" ]; then
    if [ -t 0 ]; then
      if [ -f "${config_file}" ]; then
        read -r -p "Jadikan profil default? [y/N]: " jawab
        case "${jawab}" in [yY]*) SET_DEFAULT="yes" ;; *) SET_DEFAULT="no" ;; esac
      else
        read -r -p "Jadikan profil default? [Y/n]: " jawab
        case "${jawab}" in [nN]*) SET_DEFAULT="no" ;; *) SET_DEFAULT="yes" ;; esac
      fi
    else
      if [ -f "${config_file}" ]; then SET_DEFAULT="no"; else SET_DEFAULT="yes"; fi
    fi
  fi

  DBIO_WIZ_PROFILE="${PROFILE_NAME}" \
  DBIO_WIZ_BACKEND="${BACKEND}" \
  DBIO_WIZ_CONTAINER="${CONTAINER}" \
  DBIO_WIZ_HOST="${HOST}" \
  DBIO_WIZ_PORT="${PORT}" \
  DBIO_WIZ_SCHEMA="${SCHEMA}" \
  DBIO_WIZ_USER="${DB_USER}" \
  DBIO_WIZ_PASSWORD="${PASSWORD}" \
  DBIO_WIZ_DEFAULT="${SET_DEFAULT}" \
  python3 - <<'PY'
import json
import os
from pathlib import Path

home = Path(os.environ["HOME"])
base = home / ".config/dbio"
profile_dir = base / "profiles"
profile_dir.mkdir(parents=True, exist_ok=True)
os.chmod(base, 0o700)

name = os.environ["DBIO_WIZ_PROFILE"]
connection = {
    "backend": os.environ["DBIO_WIZ_BACKEND"],
    "user": os.environ["DBIO_WIZ_USER"],
}
if connection["backend"] == "docker":
    connection["container"] = os.environ["DBIO_WIZ_CONTAINER"]
else:
    connection["host"] = os.environ["DBIO_WIZ_HOST"]
    connection["port"] = int(os.environ["DBIO_WIZ_PORT"] or 3306)
password = os.environ.get("DBIO_WIZ_PASSWORD", "")
if password:
    connection["password"] = password

profile = {
    "connection": connection,
    "schema": os.environ["DBIO_WIZ_SCHEMA"],
    "normalize": {
        "date_empty": "null",
        "timedelta_to_time": False,
        "empty_unique_varchar": "keep",
    },
    "version": {},
    "defaults": {
        "atomic": True,
        "backup": "ask",
        "retention_days": 60,
        "guard_version": False,
        "on_duplicate": "fail",
        "confirm": True,
    },
    "log_dir": "~/.local/state/dbio",
    "log_retention_days": 30,
    "log_enabled": True,
}

profile_path = profile_dir / f"{name}.json"
profile_path.write_text(json.dumps(profile, indent=2) + "\n", encoding="utf-8")
os.chmod(profile_path, 0o600)

config_path = base / "config.json"
config = {}
if config_path.exists():
    try:
        config = json.loads(config_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        config = {}
if os.environ.get("DBIO_WIZ_DEFAULT") == "yes" or not config.get("default_profile"):
    config["default_profile"] = name
config.setdefault("profiles_dir", "profiles")
config_path.write_text(json.dumps(config, indent=2) + "\n", encoding="utf-8")
os.chmod(config_path, 0o600)
print(f"Config  : {config_path}")
print(f"Profil  : {profile_path}")
PY
}

need_python

case "${ACTION}" in
  check) cmd_check ;;
  list) cmd_list ;;
  list-profiles) cmd_list_profiles ;;
  add-profile) wizard ;;
  use) cmd_use ;;
  update)
    ver="$(latest_tag)"
    [ -n "${ver}" ] || die "tidak bisa menentukan rilis terbaru (cek koneksi/repo)"
    download_version "${ver}"
    wizard
    ;;
  version)
    [ -n "${TARGET_VERSION}" ] || die "gunakan --version VERSI"
    download_version "${TARGET_VERSION#v}"
    wizard
    ;;
  install)
    if is_local_source; then
      install_local
    else
      ver="$(latest_tag)"
      [ -n "${ver}" ] || die "tidak bisa menentukan rilis terbaru"
      download_version "${ver}"
    fi
    wizard
    ;;
  *) die "aksi tidak dikenal: ${ACTION}" ;;
esac
