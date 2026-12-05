#!/usr/bin/env bash
# Installer dbio tanpa pip/pipx.
# Membuat launcher ~/.local/bin/dbio yang menunjuk ke dbio.py di folder ini.
set -euo pipefail

TOOL_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
BIN_DIR="${HOME}/.local/bin"
LAUNCHER="${BIN_DIR}/dbio"

if ! command -v python3 >/dev/null 2>&1; then
  echo "GAGAL: python3 tidak ditemukan" >&2
  exit 1
fi

python3 - <<'PY'
import sys
if sys.version_info < (3, 10):
    sys.exit("GAGAL: butuh Python 3.10+, sekarang %s" % sys.version.split()[0])
PY

mkdir -p "${BIN_DIR}"
cat > "${LAUNCHER}" <<EOF
#!/usr/bin/env bash
# managed-by: dbio-install
exec env PYTHONPATH="${TOOL_DIR}${PYTHONPATH:+:$PYTHONPATH}" python3 -m dbio "\$@"
EOF
chmod +x "${LAUNCHER}"

echo "Terpasang: ${LAUNCHER}"
echo "Target   : ${TOOL_DIR}/dbio (paket)"
"${LAUNCHER}" --version

case ":${PATH}:" in
  *":${BIN_DIR}:"*) ;;
  *)
    echo
    echo "Catatan: ${BIN_DIR} belum ada di PATH. Tambahkan ke ~/.bashrc:"
    echo "  export PATH=\"\$HOME/.local/bin:\$PATH\""
    ;;
esac
