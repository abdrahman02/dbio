#!/usr/bin/env bash
# Hapus launcher dbio (tidak menyentuh file tool/dokumentasi).
set -euo pipefail

LAUNCHER="${HOME}/.local/bin/dbio"

if [ ! -f "${LAUNCHER}" ]; then
  echo "Tidak ada launcher di ${LAUNCHER}"
  exit 0
fi

if grep -q "managed-by: dbio-install" "${LAUNCHER}"; then
  rm -f "${LAUNCHER}"
  echo "Dihapus: ${LAUNCHER}"
else
  echo "Dilewati: ${LAUNCHER} bukan launcher dbio-tool"
fi
