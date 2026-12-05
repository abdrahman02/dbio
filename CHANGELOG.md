# Changelog

Semua perubahan penting pada proyek ini dicatat di sini.
Format mengikuti [Keep a Changelog](https://keepachangelog.com/en/1.1.0/)
dan [Semantic Versioning](https://semver.org/).

## [Unreleased]

## [2.6.3] - 2026-12-05

### Changed

- README: batasan dan rencana diperbarui. Installer wizard tidak lagi
  dicantumkan sebagai belum tersedia; ditambahkan batasan preflight, restore,
  relasi, dan distribusi.

## [2.6.2] - 2026-12-05

### Changed

- README: perintah instalasi default tidak lagi menyebut versi; pemasangan
  versi tertentu dipisah ke bagian opsional.
- README: panduan job config multi-file dan aturan path relatif terhadap
  folder config.

## [2.6.1] - 2026-12-05

### Changed

- README: langkah instalasi tanpa clone (`curl` installer) dan panduan
  menambah profil baru tanpa memasang ulang.

## [2.6.0] - 2026-12-05

### Added

- Installer mode rilis: unduh tarball GitHub ke `~/.local/share/dbio/<versi>`
  dengan symlink `current`.
- Opsi `install.sh`: `--check`, `--list`, `--use`, `--update`, `--version`.
- Wizard konfigurasi interaktif dan non-interaktif (config + profil, chmod 600).
- Opsi `uninstall.sh`: `--version`, `--list`, `--all`, `--purge`, `--yes`.
- Opsi `install.sh`: `--add-profile`, `--list-profiles`.
- MIT License (`LICENSE`) dan metadata lisensi di `pyproject.toml`.

### Changed

- `--with-config` tidak menimpa config yang sudah ada.
- Menambah profil dengan nama yang sudah dipakai butuh `--force`.
- Menghapus versi aktif memindahkan `current` ke versi tersisa terbaru.
- Launcher mendukung paket (2.5+) dan versi lama (`dbio.py`).
- Launcher menandai kepemilikan (`managed-by: dbio-install`) agar aman saat uninstall.

## [2.5.0] - 2026-12-05

### Changed

- Kode dipecah menjadi paket `dbio/`: `connection`, `schema`, `normalize`,
  `filters`, `models`, `config`, `reader`, `duplicates`, `planner`, `staging`,
  `backup`, `audit`, `privileges`, `applier`, dan `cli`.
- `pyproject.toml` memakai package discovery dan entry point `dbio.cli:main`.
- Launcher memakai `python -m dbio`.

### Added

- Entry point `python -m dbio`.
- `dbio.py` di root dipertahankan sebagai shim kompatibilitas.
- Tes konsistensi versi paket dengan `pyproject.toml`.

## [2.4.0] - 2026-12-05

### Added

- Log eksekusi di `~/.local/state/dbio/`: ringkasan harian dan JSON per run.
- Opsi `--log-dir`, `--no-log`, `--log-retention-days`; field profil
  `log_dir`, `log_enabled`, `log_retention_days`.
- Password disamarkan dari argumen yang dicatat.

## [2.3.0] - 2026-12-05

### Added

- `--staging-schema NAMA` untuk memakai schema staging yang sudah disiapkan
  admin, sehingga import bisa berjalan tanpa izin `CREATE/DROP DATABASE`.
  Tabel sementara `tmp_<tabel>_<pid>` dibuat lalu dihapus otomatis.
- Preflight izin sebelum staging: membaca `SHOW GRANTS` dan memeriksa izin
  schema staging serta tabel target, dengan saran perintah `GRANT` yang tepat.
- Preflight izin sebelum restore (`SELECT`, `INSERT`, `DELETE`).
- Opsi `--no-preflight` untuk melewati pemeriksaan izin.
- Field profil `staging_schema` dan `preflight`.

### Fixed

- Restore tetap atomik: statement `ALTER TABLE ... KEYS` dan `LOCK TABLES`
  dari file dump dibuang karena DDL memicu implicit commit.
- Dump backup baru memakai `--skip-disable-keys` agar tidak menulis DDL
  tersebut.

## [2.2.0] - 2026-12-05

### Added

- Profil koneksi (`~/.config/dbio/profiles/`), tanpa kredensial di kode.
- Backend koneksi `docker` dan `mysql-cli`.
- Guard versi berbasis pola/kolom yang ditentukan profil.
- Normalisasi yang dapat diatur per profil (`date_empty`,
  `timedelta_to_time`, `empty_unique_varchar`).
- Contoh generik dan unit test.

### Changed

- Password dikirim lewat environment (`MYSQL_PWD`), bukan argumen proses.
- Repo dipisahkan dari konfigurasi privat pengguna.

## [2.1.0] - 2026-12-05

### Added

- Pratinjau rencana + konfirmasi sebelum eksekusi.
- Backup opsional dan restore dengan pratinjau.
- Filter `--where` (`AND`/`OR`/`IN`/`LIKE`/`IS NULL`); `--filter` sebagai alias.
- Cek relasi manual (`--ref`) dan mode `fail`/`warn`.
- Fast path `LOAD DATA` untuk staging.
- Config job (`--config`) dan chunking `INSERT`.

## [2.0.0] - 2026-12-05

### Added

- Staging, verifikasi per kolom, transaksi atomic/per-tabel.
- Deteksi duplikat pada semua unique index.
- Backup/restore berbasis manifest.
