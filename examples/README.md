# Contoh generik

Data sintetis untuk mencoba `dbio` tanpa menyentuh database sungguhan.

| File | Isi |
|---|---|
| `customers.csv` | 3 pelanggan (satu tanggal kosong) |
| `orders.csv` | 3 order (satu akan difilter) |
| `job.json` | contoh job config: 2 file, filter `where`, dan cek relasi |

## 1. Siapkan database uji

```sql
CREATE DATABASE dbio_demo;

CREATE TABLE dbio_demo.customers (
  customer_id INT NOT NULL PRIMARY KEY,
  name        VARCHAR(50),
  email       VARCHAR(100) UNIQUE,
  created_on  DATE
);

CREATE TABLE dbio_demo.orders (
  order_id    INT NOT NULL PRIMARY KEY,
  customer_id INT,
  status      VARCHAR(10),
  total       DECIMAL(10,2),
  ordered_on  DATE
);
```

## 2. Siapkan profil

Salin `profiles/example.json` ke `~/.config/dbio/profiles/lokal.json`, lalu sesuaikan
koneksi dan `schema`-nya (`dbio_demo`), kemudian:

```bash
chmod 600 ~/.config/dbio/profiles/lokal.json
```

## 3. Jalankan

```bash
# pratinjau
dbio import --config examples/job.json --profile lokal

# eksekusi
dbio import --config examples/job.json --profile lokal --apply
```

Yang diharapkan pada pratinjau:

- `customers`: 3 INSERT (tanggal kosong menjadi NULL)
- `orders`: 2 INSERT (hanya `status='NEW'`)
- cek relasi `orders.customer_id → customers.customer_id`: OK

## 4. Coba guard versi

Tambahkan `row_version INT` di tabel, isi `version.column` pada profil, lalu
import ulang dengan nilai versi lebih rendah untuk melihat blokir dan
`--force-versi`.
