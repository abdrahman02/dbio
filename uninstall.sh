#!/usr/bin/env bash
# Hapus instalasi dbio.
#
#   bash uninstall.sh                    # hapus launcher saja
#   bash uninstall.sh --list             # daftar versi terpasang
#   bash uninstall.sh --version 2.4.0    # hapus satu versi (aktif dipindah otomatis)
#   bash uninstall.sh --all --yes        # launcher + semua versi terunduh
#   bash uninstall.sh --purge --yes      # semuanya, termasuk config
set -euo pipefail

LAUNCHER="${HOME}/.local/bin/dbio"
DATA_DIR="${HOME}/.local/share/dbio"
CONFIG_DIR="${HOME}/.config/dbio"
MARKER="managed-by: dbio-install"

ALL=0
PURGE=0
YES=0
LIST=0
VERSION=""

while [ $# -gt 0 ]; do
  case "$1" in
    --list) LIST=1 ;;
    --version) VERSION="${2:-}"; shift ;;
    --all) ALL=1 ;;
    --purge) PURGE=1; ALL=1 ;;
    --yes) YES=1 ;;
    -h|--help) sed -n '2,10p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
    *) echo "argumen tidak dikenal: $1" >&2; exit 1 ;;
  esac
  shift
done

active_version() {
  [ -L "${DATA_DIR}/current" ] && basename "$(readlink "${DATA_DIR}/current")" || true
}

versions() {
  [ -d "${DATA_DIR}" ] || return 0
  for dir in "${DATA_DIR}"/*; do
    [ -d "${dir}" ] || continue
    name="$(basename "${dir}")"
    [ "${name}" = "current" ] && continue
    echo "${name}"
  done | sort -V
}

launcher_is_release() {
  [ -f "${LAUNCHER}" ] && grep -q "${DATA_DIR}/current" "${LAUNCHER}"
}

remove_launcher() {
  if launcher_is_release; then
    rm -f "${LAUNCHER}"
    echo "Dihapus: ${LAUNCHER}"
  fi
}

if [ "${LIST}" -eq 1 ]; then
  aktif="$(active_version)"
  mapfile -t daftar < <(versions)
  if [ "${#daftar[@]}" -eq 0 ]; then
    echo "belum ada versi terpasang"
  else
    for v in "${daftar[@]}"; do
      if [ "${v}" = "${aktif}" ]; then
        echo "  * ${v} (aktif)"
      else
        echo "    ${v}"
      fi
    done
  fi
  exit 0
fi

if [ -n "${VERSION}" ] && [ "${ALL}" -eq 1 ]; then
  echo "GAGAL: --version dan --all tidak bisa digabung" >&2
  exit 1
fi

if [ -n "${VERSION}" ]; then
  VERSION="${VERSION#v}"
  [ -d "${DATA_DIR}/${VERSION}" ] || { echo "GAGAL: versi ${VERSION} tidak terpasang" >&2; exit 1; }
  aktif="$(active_version)"
  rm -rf "${DATA_DIR}/${VERSION}"
  echo "Dihapus: ${DATA_DIR}/${VERSION}"

  if [ "${aktif}" = "${VERSION}" ]; then
    mapfile -t sisa < <(versions)
    if [ "${#sisa[@]}" -gt 0 ]; then
      baru="${sisa[${#sisa[@]}-1]}"
      ln -sfn "${baru}" "${DATA_DIR}/current"
      echo "Versi aktif dipindah ke: ${baru}"
      if launcher_is_release; then
        "${LAUNCHER}" --version || true
      fi
    else
      rm -f "${DATA_DIR}/current"
      remove_launcher
      echo "Tidak ada versi tersisa; launcher dihapus."
    fi
  fi
  exit 0
fi

# default: launcher saja
if [ -f "${LAUNCHER}" ]; then
  if grep -q "${MARKER}" "${LAUNCHER}"; then
    rm -f "${LAUNCHER}"
    echo "Dihapus: ${LAUNCHER}"
  else
    echo "Dilewati: ${LAUNCHER} bukan launcher dbio-installer"
  fi
else
  echo "Tidak ada launcher di ${LAUNCHER}"
fi

if [ "${ALL}" -eq 1 ]; then
  if [ -d "${DATA_DIR}" ]; then
    rm -rf "${DATA_DIR}"
    echo "Dihapus: ${DATA_DIR}"
  fi
fi

if [ "${PURGE}" -eq 1 ]; then
  if [ "${YES}" -ne 1 ]; then
    echo "Untuk menghapus config, jalankan ulang dengan --purge --yes" >&2
    exit 1
  fi
  rm -rf "${CONFIG_DIR}"
  echo "Dihapus: ${CONFIG_DIR}"
fi
