# dbio — Import CSV ke MariaDB/MySQL

Tool CLI untuk mengimport CSV dengan aman:

```
validasi → cek duplikat → staging → verifikasi → guard versi → cek relasi
        → PRATINJAU → konfirmasi/backup → transaksi → verifikasi
```

Tidak ada data yang masuk ke tabel asli sebelum pratinjau dan konfirmasi.

---

## 1. Prasyarat

| Kebutuhan | Keterangan |
|---|---|
| Python | 3.10+ |
| Database | MariaDB/MySQL yang bisa diakses |
| Salah satu backend | `docker` (client `mysql` di container) **atau** `mysql-cli` (client `mysql` di host) |
| CSV | header harus sama nama **dan urutan** dengan kolom tabel |

Tanpa dependency Python eksternal.

---

## 2. Instalasi

Tanpa pip/pipx. Ada dua cara memasang:

### Opsi A — tanpa clone (hanya unduh installer)

```bash
mkdir -p ~/Downloads && cd ~/Downloads
curl -fsSLO https://raw.githubusercontent.com/abdrahman02/dbio/main/install.sh
less install.sh          # periksa isi script sebelum dijalankan
bash install.sh --with-config
```

- Tanpa `--version`, installer otomatis memakai **rilis terbaru**.
- `--with-config` menjalankan wizard profil awal; gunakan `--no-config` bila
  ingin membuat profil belakangan.
- Butuh `python3` 3.10+, `curl`, dan `tar`.

### Opsi B — dari repo (clone)

```bash
git clone https://github.com/abdrahman02/dbio.git
cd dbio
bash install.sh --with-config
```

Installer mendukung dua mode:

- **Sumber**: launcher menunjuk langsung ke folder repo.
- **Rilis**: tarball diunduh ke `~/.local/share/dbio/<versi>`.

### Memasang versi tertentu (opsional)

Hanya diperlukan untuk pinning atau rollback:

```bash
bash install.sh --version 2.4.0
```

Untuk pemakaian normal, cukup `bash install.sh` atau `bash install.sh --update`
agar selalu memakai rilis terbaru.

```bash
bash install.sh                    # sumber (jika ada) atau rilis terbaru
bash install.sh --update           # unduh rilis terbaru
bash install.sh --version X.Y.Z    # pasang versi tertentu (opsional)
bash install.sh --check            # status instalasi & konflik
bash install.sh --list             # versi terpasang
bash install.sh --use 2.4.0        # pindah versi aktif
bash install.sh --with-config      # wizard konfigurasi awal
bash install.sh --add-profile      # tambah profil baru (tanpa instalasi ulang)
bash install.sh --list-profiles    # daftar profil & default
bash install.sh --no-config        # tanpa wizard (default)
```

Profil **tidak terikat versi**. Versi terbaru cukup dipasang sekali; untuk
menambah profil baru gunakan `--add-profile`. `--with-config` tidak menimpa
config yang sudah ada; profil dengan nama sama perlu `--force`.

Wizard konfigurasi juga bisa non-interaktif:

```bash
bash install.sh --with-config --force \
  --profile-name lokal --backend mysql-cli \
  --host 127.0.0.1 --port 3306 --schema dbio_demo \
  --user dbio --password RAHASIA --set-default yes
```

Hasilnya:

```
~/.local/bin/dbio                     # launcher
~/.local/share/dbio/<versi>/          # kode (mode rilis)
~/.local/share/dbio/current -> <versi>
~/.config/dbio/config.json            # chmod 600
~/.config/dbio/profiles/<nama>.json   # chmod 600
```

### Menambah profil baru

Profil **tidak terikat versi**; tidak perlu memasang ulang dbio.

```bash
# interaktif
bash install.sh --add-profile

# non-interaktif
bash install.sh --add-profile \
  --profile-name kantor2 \
  --backend mysql-cli \
  --host 127.0.0.1 --port 3306 \
  --schema dbio_kantor --user dbio --password RAHASIA \
  --set-default no

# lihat daftar profil
bash install.sh --list-profiles
```

Ketentuan:

- `--with-config` tidak menimpa config yang sudah ada.
- Profil dengan nama yang sudah dipakai perlu `--force` untuk ditimpa.
- Default hanya berubah jika `--set-default yes` (atau dijawab `y` saat
  interaktif).
- Profil juga bisa dibuat manual di `~/.config/dbio/profiles/<nama>.json`;
  contoh struktur lengkap ada di [`profiles/example.json`](profiles/example.json).
- Jika memakai backend `docker`, ganti `--host/--port` dengan `--container NAMA`.

Uninstall:

```bash
bash uninstall.sh                    # launcher saja
bash uninstall.sh --list             # daftar versi terpasang
bash uninstall.sh --version 2.4.0    # hapus satu versi
bash uninstall.sh --all --yes        # launcher + semua versi
bash uninstall.sh --purge --yes      # semuanya, termasuk config
```

Jika versi yang dihapus sedang aktif, `current` otomatis dipindah ke versi
tersisa terbaru. Jika tidak ada versi tersisa, launcher ikut dihapus.

Launcher memakai `python -m dbio` untuk paket 2.5+, dan otomatis memakai
`dbio.py` untuk versi lama. Saat menjalankan dari sumber:

```bash
python3 -m dbio --version
python3 dbio.py --version     # shim kompatibilitas
```

### Struktur paket

```
dbio/
├── __init__.py     # versi + re-export
├── __main__.py     # entry point `python -m dbio`
├── cli.py          # argparse + orkestrasi perintah
├── config.py       # profil, settings, merge
├── connection.py   # backend docker / mysql-cli
├── schema.py       # kolom, index, PK, kolom versi
├── normalize.py    # aturan normalisasi
├── filters.py      # parser `where`
├── reader.py       # baca CSV
├── duplicates.py   # deteksi duplikat batch
├── planner.py      # rencana, guard versi, relasi
├── staging.py      # INSERT / LOAD DATA + verifikasi
├── privileges.py   # preflight izin
├── backup.py       # backup & restore
├── applier.py      # terapkan ke tabel asli
├── audit.py        # log eksekusi
├── models.py       # dataclass bersama
├── errors.py       # DbioError
└── version.py      # sumber versi
dbio.py             # shim kompatibilitas
```

---

## 3. Profil & koneksi

Kredensial **tidak pernah** ditanam di kode. Semua lewat profil.

- Config aplikasi: `~/.config/dbio/config.json`
- Profil: `~/.config/dbio/profiles/<nama>.json`
- Bisa juga dari repo: `profiles/<nama>.json`

```json
// ~/.config/dbio/config.json
{
  "default_profile": "lokal",
  "profiles_dir": "profiles"
}
```

```json
// ~/.config/dbio/profiles/lokal.json  (chmod 600)
{
  "connection": {
    "backend": "mysql-cli",
    "host": "127.0.0.1",
    "port": 3306,
    "user": "dbio",
    "password": "RAHASIA"
  },
  "schema": "dbio_demo",
  "staging_schema": null,
  "normalize": {
    "date_empty": "null",
    "timedelta_to_time": false,
    "empty_unique_varchar": "keep"
  },
  "version": { "column": null, "pattern": null },
  "log_dir": "~/.local/state/dbio",
  "log_retention_days": 30,
  "log_enabled": true,
  "defaults": {
    "atomic": true,
    "backup": "ask",
    "retention_days": 60,
    "guard_version": false,
    "on_duplicate": "fail",
    "confirm": true,
    "preflight": true
  }
}
```

### Backend

| Backend | Cara konek | Butuh |
|---|---|---|
| `docker` | `docker exec <container> mysql` | Docker + container |
| `mysql-cli` | `mysql -h host -P port` | client `mysql` di host |

Password dikirim lewat environment (`MYSQL_PWD`), tidak lewat argumen proses.

### Override lewat CLI / env

```bash
dbio check --profile lokal --map a.csv=tabel
dbio check --backend mysql-cli --host 127.0.0.1 --user dbio --schema dbio_demo ...
```

Env: `DBIO_PROFILE`, `DBIO_CONFIG`, `DB_BACKEND`, `DB_HOST`, `DB_PORT`,
`DB_USER`, `DB_PASSWORD`, `DB_CONTAINER`, `DB_SCHEMA`.

Prioritas: **CLI > env > profil > default kode**.

---

## 4. Perintah

```bash
dbio --version
dbio --help
dbio import --help

dbio check  --map file.csv=tabel            # read-only
dbio import --map file.csv=tabel            # pratinjau
dbio import --map file.csv=tabel --apply    # eksekusi (minta konfirmasi)
dbio import --map file.csv=tabel --apply --yes
dbio restore ~/backups/db/backup_*.sql --plan-only
```

---

## 5. Opsi

### Input

| Opsi | Keterangan |
|---|---|
| `--map FILE=TABEL` | Boleh diulang; beberapa file boleh ke tabel yang sama |
| `--config FILE.json` | Job config (files/refs/where) |
| `--where FILE:EKSPRESI` | Filter baris |
| `--filter FILE:EKSPRESI` | Alias lama `--where` |

### Perilaku

| Opsi | Default | Keterangan |
|---|---|---|
| `--apply` | mati | Tanpa ini hanya pratinjau |
| `--plan-only` | mati | Pratinjau lalu keluar |
| `--yes` | mati | Lewati konfirmasi (wajib non-interaktif) |
| `--no-confirm` | mati | Setara `--yes` |
| `--atomic` / `--per-table` | atomic | Satu transaksi semua tabel / per tabel |
| `--on-duplicate fail\|skip` | `fail` | Duplikat dalam batch |
| `--chunk N` | `0` | Baris per `INSERT` |
| `--fast` / `--no-fast` | auto | Paksa `LOAD DATA` / `INSERT` |
| `--fast-threshold N` | `5000` | Ambang baris untuk `LOAD DATA` |
| `--guard-version` / `--no-guard-version` | profil | Guard versi |
| `--force-versi` | mati | Lanjut walau versi CSV lebih rendah |
| `--version-column KOLOM` | – | Kolom versi eksplisit |
| `--ref ANAK.KOLOM=INDUK.KOLOM` | – | Cek relasi manual |
| `--ref-mode fail\|warn` | `fail` | Perilaku relasi yatim |
| `--staging-schema NAMA` | – | Pakai schema staging yang sudah ada (tanpa `CREATE/DROP DATABASE`) |
| `--no-preflight` | mati | Lewati pemeriksaan izin sebelum staging/restore |
| `--log-dir DIR` | `~/.local/state/dbio` | Lokasi log eksekusi |
| `--no-log` | mati | Jangan tulis log |
| `--log-retention-days N` | `30` | Umur maksimal file log |
| `--backup` / `--no-backup` | profil | Backup baris yang ditimpa |
| `--backup-dir DIR` | `~/backups/db` | Lokasi backup |
| `--retention-days N` | `60` | Retensi backup |

### Koneksi

`--profile`, `--backend`, `--host`, `--port`, `--container`, `--user`,
`--password`, `--schema`.

---

## 6. Filter `where`

```bash
--where "orders.csv:status='NEW'"
--where "orders.csv:status IN ('NEW','PAID') AND total >= 100"
--where "customers.csv:email IS NULL OR email LIKE '%@example.com'"
```

Operator: `= != <> > >= < <= IN LIKE IS NULL`, dengan `AND`/`OR`/`NOT`.

---

## 7. Normalisasi

Default generik (aman untuk data apa pun):

| Kondisi | Perlakuan |
|---|---|
| tanggal kosong | `NULL` |
| tanggal tidak valid | `NULL` + peringatan |
| jam `"0 days HH:MM:SS"` | **ditolak** dengan pesan; aktifkan `timedelta_to_time` di profil bila ingin dikonversi |
| angka kosong | `NULL` |
| varchar kosong | `''` |
| varchar kosong pada unique index | dipertahankan + peringatan; profil dapat memilih `null` |
| baris seluruhnya kosong | dilewati |
| BOM/CRLF | dinormalisasi |

Profil dapat mengubah tiga aturan: `date_empty`, `timedelta_to_time`,
`empty_unique_varchar`.

---

## 8. Guard versi

Tanpa kolom versi, guard tidak berjalan. Aktifkan dengan:

- profil: `"version": { "pattern": "{table}versi" }` atau `"column": "row_version"`
- CLI: `--version-column row_version`

Baris UPDATE dengan versi CSV < DB → diblokir, kecuali `--force-versi`.

---

## 9. Duplikat, relasi, staging, izin

- **Duplikat batch**: dicek terhadap semua unique index; default gagal, `--on-duplicate=skip` melewati.
- **Relasi**: hanya yang dideklarasikan (`--ref`), mode `fail`/`warn`.

### Staging

| Mode | Perilaku | Butuh |
|---|---|---|
| default | buat database `tmp_imp`, isi, verifikasi, lalu hapus | `CREATE`, `DROP` pada `tmp_imp` |
| `--staging-schema NAMA` | pakai schema yang sudah disiapkan admin; tool membuat tabel `tmp_<tabel>_<pid>` lalu menghapusnya | `CREATE`, `DROP`, DML pada schema itu |

Data staging diisi lewat `INSERT` atau `LOAD DATA` (otomatis ≥ 5000 baris), lalu
diverifikasi per kolom sebelum menyentuh tabel asli.

### Preflight izin

Sebelum staging, tool membaca `SHOW GRANTS` dan memeriksa:

| Objek | Izin |
|---|---|
| schema staging | `CREATE`, `DROP`, `INSERT`, `SELECT`, `UPDATE`, `DELETE` |
| tabel target | `SELECT`; `INSERT`/`UPDATE` sesuai rencana |
| restore | `SELECT`, `INSERT`, `DELETE` |

Jika kurang, proses berhenti dengan perintah `GRANT` yang tepat:

```
GAGAL: izin database kurang untuk menjalankan import.
  staging `dbio_staging`: butuh CREATE, DROP, ...
    GRANT CREATE, DROP, ... ON `dbio_staging`.* TO 'app'@'host';
Alternatif: minta admin menyiapkan schema staging, lalu pakai --staging-schema.
```

`--no-preflight` melewati pemeriksaan ini (mis. bila `SHOW GRANTS` tidak
merepresentasikan hak sebenarnya karena role).

---

## 10. Backup & restore

Backup opsional (ditawarkan bila ada baris yang akan ditimpa). Berisi `.sql` +
`.json` (manifest). Restore menampilkan pratinjau (menimpa/baru, peringatan versi
turun) sebelum eksekusi, dan berjalan dalam satu transaksi.

```bash
dbio restore ~/backups/db/backup_20261205_145315.sql --plan-only
dbio restore ~/backups/db/backup_20261205_145315.sql --yes
```

---

## 11. Log eksekusi

Setiap eksekusi dicatat ke `~/.local/state/dbio/` (dapat diubah):

```
~/.local/state/dbio/
├── dbio-2026-12-05.log              # ringkasan harian, mudah dibaca
└── runs/20261205_204913_93407.jsonl # detail satu eksekusi (JSON)
```

Isi catatan: versi, waktu & durasi, perintah, profil, koneksi (backend,
container/host, schema, user), file & tabel, jumlah INSERT/UPDATE, path backup,
exit code, dan pesan error.

Keamanan:

- Password **tidak pernah** ditulis; argumen `--password` disamarkan menjadi `***`.
- Log disimpan lokal, bukan di repo.
- Retensi default 30 hari (`--log-retention-days`), file lama dipangkas otomatis.

Matikan dengan `--no-log` atau `"log_enabled": false` di profil.

## 12. Job config

Untuk import beberapa file tanpa menulis `--map` berulang.

### Contoh

Struktur folder:

```
~/kerja/2026-11/
├── import.json
└── csv/
    ├── customers.csv
    ├── orders.csv
    └── products.csv
```

`import.json`:

```json
{
  "schema": "dbio_demo",
  "atomic": true,
  "files": [
    { "path": "csv/customers.csv", "table": "customers" },
    { "path": "csv/orders.csv", "table": "orders" },
    { "path": "csv/products.csv", "table": "products" }
  ]
}
```

Jalankan dari folder mana pun:

```bash
dbio check  --config ~/kerja/2026-11/import.json
dbio import --config ~/kerja/2026-11/import.json --apply
```

### Path relatif dihitung dari folder config

`files[].path` yang relatif mengikuti **folder file config**, bukan current
working directory. Contoh: perintah di atas dijalankan dari `/tmp`, tetapi
`csv/customers.csv` tetap dibaca dari `~/kerja/2026-11/csv/customers.csv`.

Path absolut dan `~` juga didukung:

```json
{ "path": "/data/2026-11/customers.csv", "table": "customers" }
{ "path": "~/Downloads/customers.csv", "table": "customers" }
```

Aturan ini hanya berlaku untuk `files[].path`; `backup_dir` dan `log_dir`
memakai aturannya sendiri.

### Filter, relasi, dan opsi lain

```json
{
  "schema": "dbio_demo",
  "atomic": true,
  "backup": "ask",
  "files": [
    { "path": "customers.csv", "table": "customers" },
    { "path": "orders.csv", "table": "orders", "where": "status='NEW'" }
  ],
  "refs": [
    { "child": "orders.customer_id", "parent": "customers.customer_id", "mode": "fail" }
  ]
}
```

Nilai dari CLI tetap menimpa config (mis. `--schema`, `--per-table`,
`--no-backup`, `--where` tambahan).

---

## 13. Exit code

| Kode | Arti |
|---|---|
| 0 | Sukses / pratinjau selesai |
| 1 | Dibatalkan, ada temuan, atau SQL error |
| 2 | Argumen salah |

---

## 14. Unit test

```bash
python3 -m unittest discover -s tests -v
```

Saat ini 25 tes (termasuk parser izin dan normalisasi).

---

## 15. Batasan & rencana

### Batasan saat ini

- Hanya primary key **satu kolom** (bukan composite seperti
  `PRIMARY KEY (order_id, product_id)`). Composite **unique index** tetap
  didukung untuk deteksi duplikat.
- Staging membutuhkan izin `CREATE`/`DROP` pada schema staging; gunakan
  `--staging-schema` bila izin terbatas.
- Preflight izin bergantung pada `SHOW GRANTS`; jika hak berasal dari role yang
  tidak terekspos, gunakan `--no-preflight`.
- `LOAD DATA` membutuhkan `local_infile=ON` di server.
- Satu `--config` per pemanggilan; beberapa config tidak bisa digabung.
- Cek relasi bersifat manual dan satu tingkat (`--ref`); belum multi-hop atau
  preset relasi.
- Restore hanya untuk file backup yang dibuat `dbio` (butuh manifest `.json`).
- Installer mengunduh source tarball dari repo publik; repo privat memerlukan
  clone dan `git`.
- Belum tersedia paket PyPI/pipx maupun installer Windows (`install.ps1`).
- `dbio.py` di root hanya shim kompatibilitas; kode utama ada di paket `dbio/`.

### Rencana

- CI (unit test + guard) pada setiap PR.
- Publikasi PyPI/pipx.
- Installer Windows.
- Validasi relasi bertingkat dan preset relasi di profil.
- Verifikasi checksum opsional untuk unduhan rilis.

---

## 16. Lisensi

[MIT License](LICENSE) © 2026 M. Abdul Rahman.
