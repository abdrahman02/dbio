# Aturan lokal — dbio

## Commit & riwayat (WAJIB)

- **Jangan** menjalankan `git commit`, `git commit --amend`, `git rebase`,
  `git reset`, `git tag`, atau `git push` tanpa izin/perintah eksplisit dari pemilik repo.
- Jangan mengubah commit yang sudah ada.
- Setelah selesai mengubah kode, ajukan:
  1. ringkasan perubahan per file,
  2. usulan pesan commit (format conventional),
  3. perintah yang akan dijalankan.
  Lalu tunggu review manual pemilik repo.
- Format pesan: `type(scope): Subject`
  - `type`: feat, fix, chore, refactor, docs, style, test
  - Bahasa Inggris, imperative, subjek maksimal 50 karakter, tanpa titik di akhir.
- Jalankan `~/.config/dbio/check-public.sh` sebelum mengusulkan commit.
- **Selalu siapkan file rilis** pada setiap penyerahan perubahan: naikkan versi
  (paket + `pyproject.toml`) dan perbarui `CHANGELOG.md`. Pemilik repo hanya
  perlu review dan melakukan commit.
- **Selalu sertakan perintah hapus branch** (lokal dan remote) pada akhir
  penyerahan, untuk housekeeping.
- Jangan pernah meng-commit kredensial, config lokal, log, atau backup.

## Lingkup repo

- Publik: mesin generik, profil contoh, data sintetis, dokumentasi generik.
- Privat (di luar repo): profil koneksi dan kredensial di `~/.config/dbio/`.

## Gaya kode

- Python 3.10+, tanpa dependency eksternal.
- Komentar secukupnya, menjelaskan "kenapa", bukan mengulang kode.
- Jangan menanam kredensial atau menambah tipe `any`.
- Tes: `python3 -m unittest discover -s tests -v`.
