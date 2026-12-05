#!/usr/bin/env python3
"""Unit test untuk fungsi inti dbio (tanpa database).

Jalankan:
    python3 -m unittest discover -s ~/Projects/dbio/tests -v
"""

import os
import re
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import dbio


def spec_lengkap():
    return {
        "nama": {"kind": "varchar", "full": "varchar(10)", "nullable": "YES"},
        "umur": {"kind": "int", "full": "int(11)", "nullable": "YES"},
        "tgl": {"kind": "date", "full": "date", "nullable": "YES"},
        "jam": {"kind": "time", "full": "time", "nullable": "YES"},
    }


class TestNormalisasi(unittest.TestCase):
    def setUp(self):
        self.rules = dict(dbio.RULES)

    def tearDown(self):
        dbio.RULES.clear()
        dbio.RULES.update(self.rules)

    def test_jam_timedelta(self):
        dbio.RULES["timedelta_to_time"] = True
        meta = spec_lengkap()["jam"]
        self.assertEqual(dbio.normalize("0 days 00:00:00", meta, False)[0], "00:00:00")
        self.assertEqual(dbio.normalize("0 days 18:20:26", meta, False)[0], "18:20:26")
        self.assertEqual(dbio.normalize("1 day 02:03:04", meta, False)[0], "02:03:04")
        self.assertEqual(dbio.normalize("00:00:00", meta, False)[0], "00:00:00")

    def test_timedelta_default_tidak_diubah(self):
        meta = spec_lengkap()["jam"]
        nilai, catatan = dbio.normalize("0 days 18:20:26", meta, False)
        self.assertIsNone(nilai)
        self.assertIn("timedelta_to_time", catatan)

    def test_jam_tidak_valid(self):
        meta = spec_lengkap()["jam"]
        self.assertIsNone(dbio.normalize("18:20", meta, False)[0])
        self.assertIsNone(dbio.normalize("", meta, False)[0])
        self.assertIsNotNone(dbio.normalize("18:20", meta, False)[1])

    def test_tanggal(self):
        meta = spec_lengkap()["tgl"]
        self.assertEqual(dbio.normalize("2026-12-01", meta, False)[0], "2026-12-01")
        self.assertIsNone(dbio.normalize("", meta, False)[0])
        self.assertIsNone(dbio.normalize("0 days 00:00:00", meta, False)[0])

    def test_angka_kosong_jadi_null(self):
        meta = spec_lengkap()["umur"]
        self.assertIsNone(dbio.normalize("", meta, False)[0])
        self.assertEqual(dbio.normalize("12", meta, False)[0], "12")

    def test_varchar_unique_kosong(self):
        meta = spec_lengkap()["nama"]
        # default generik: kosong dipertahankan, hanya diberi peringatan
        self.assertEqual(dbio.normalize("", meta, True)[0], "")
        # profil yang memilih null
        dbio.RULES["empty_unique_varchar"] = "null"
        self.assertIsNone(dbio.normalize("", meta, True)[0])
        self.assertEqual(dbio.normalize("", meta, False)[0], "")


class TestWhere(unittest.TestCase):
    def setUp(self):
        self.spec = spec_lengkap()
        self.baris = [
            {"nama": "X1", "umur": "2", "tgl": None, "jam": None},
            {"nama": "X2", "umur": "1", "tgl": "2026-01-01", "jam": None},
            {"nama": "Y", "umur": "5", "tgl": None, "jam": None},
        ]
        self.numerik = {"umur"}

    def uji(self, ekspresi):
        where = dbio.build_where(ekspresi, self.spec)
        return [dbio.evaluate(where, b, self.numerik) for b in self.baris]

    def test_and_or_kurung(self):
        self.assertEqual(self.uji("nama='X1' AND (umur>=2 OR tgl IS NULL)"), [True, False, False])

    def test_in_dan_not(self):
        self.assertEqual(self.uji("umur IN (1,5) AND NOT (nama='Y')"), [False, True, False])

    def test_like_tanpa_bedakan_huruf(self):
        self.assertEqual(self.uji("nama LIKE 'x%'"), [True, True, False])

    def test_kolom_tidak_ada(self):
        with self.assertRaises(dbio.WhereError):
            dbio.build_where("salah=1", self.spec)

    def test_ekspresi_rusak(self):
        with self.assertRaises(dbio.WhereError):
            dbio.build_where("umur IN (1,2", self.spec)


class TestLain(unittest.TestCase):
    def test_parse_ref(self):
        ref = dbio.parse_ref("orders.customer_id=customers.customer_id", "warn")
        self.assertEqual((ref.child_table, ref.child_column), ("orders", "customer_id"))
        self.assertEqual((ref.parent_table, ref.parent_column), ("customers", "customer_id"))
        self.assertEqual(ref.mode, "warn")

    def test_parse_ref_salah(self):
        with self.assertRaises(dbio.DbioError):
            dbio.parse_ref("customer_id", "fail")

    def test_chunked(self):
        self.assertEqual(list(dbio.chunked([1, 2, 3, 4, 5], 2)), [[1, 2], [3, 4], [5]])
        self.assertEqual(list(dbio.chunked([1, 2], 0)), [[1, 2]])

    def test_like_regex(self):
        pola = dbio.like_to_regex("a_c%")
        self.assertTrue(pola.match("abcXYZ"))
        self.assertFalse(pola.match("ac"))

    def test_fast_csv_null_dan_escape(self):
        rows = [dbio.Row({"a": None, "b": "x\\y", "c": "p,q", "d": ""}, "f.csv", 2)]
        text = dbio.fast_csv_text(rows, ["a", "b", "c", "d"])
        self.assertTrue(text.startswith("\\N,"))
        self.assertIn("x\\\\y", text)
        self.assertIn('"p,q"', text)

    def test_fast_enabled(self):
        settings = dbio.Settings()
        self.assertFalse(dbio.fast_enabled(settings, 10))
        self.assertTrue(dbio.fast_enabled(settings, 5000))
        settings.fast = "always"
        self.assertTrue(dbio.fast_enabled(settings, 1))
        settings.fast = "never"
        self.assertFalse(dbio.fast_enabled(settings, 100000))

    def test_config_field_tidak_dikenal(self):
        import tempfile
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as handle:
            handle.write('{"atomicx": true}')
            nama = handle.name
        try:
            with self.assertRaises(dbio.DbioError):
                dbio.load_config(Path(nama))
        finally:
            Path(nama).unlink(missing_ok=True)


class TestGrants(unittest.TestCase):
    def test_global_all(self):
        grants = dbio.parse_grants("GRANT ALL PRIVILEGES ON *.* TO 'root'@'localhost'")
        self.assertTrue(dbio.has_privilege(grants, "SELECT", "apa_saja", "tabel"))
        self.assertTrue(dbio.has_privilege(grants, "DROP", "apa_saja"))

    def test_database_dan_tabel(self):
        teks = "\n".join([
            "GRANT SELECT, INSERT ON `db1`.* TO 'u'@'%'",
            "GRANT UPDATE ON `db1`.`tbl` TO 'u'@'%'",
        ])
        grants = dbio.parse_grants(teks)
        self.assertTrue(dbio.has_privilege(grants, "SELECT", "db1", "tbl"))
        self.assertTrue(dbio.has_privilege(grants, "UPDATE", "db1", "tbl"))
        self.assertFalse(dbio.has_privilege(grants, "UPDATE", "db1", "lain"))
        self.assertFalse(dbio.has_privilege(grants, "DELETE", "db1"))

    def test_usage_tidak_dihitung(self):
        grants = dbio.parse_grants("GRANT USAGE ON *.* TO 'u'@'%'")
        self.assertFalse(dbio.has_privilege(grants, "SELECT", "db1"))

    def test_format_tidak_dikenal(self):
        self.assertEqual(dbio.parse_grants("bukan grant"), [])


class TestAudit(unittest.TestCase):
    def test_sanitize_argv(self):
        hasil = dbio.sanitize_argv(
            ["import", "--password", "rahasia", "--map", "x.csv=y"])
        self.assertNotIn("rahasia", hasil)
        self.assertEqual(hasil[2], "***")
        hasil = dbio.sanitize_argv(["--password=rahasia", "check"])
        self.assertEqual(hasil[0], "--password=***")

    def test_prune_logs(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            runs = base / "runs"
            runs.mkdir()
            lama = runs / "lama.jsonl"
            lama.write_text("{}")
            os.utime(lama, (0, 0))
            baru = runs / "baru.jsonl"
            baru.write_text("{}")
            dbio.prune_logs(base, 30)
            self.assertFalse(lama.exists())
            self.assertTrue(baru.exists())


class TestVersi(unittest.TestCase):
    def test_versi_konsisten_dengan_pyproject(self):
        root = Path(__file__).resolve().parents[1]
        isi = (root / "pyproject.toml").read_text(encoding="utf-8")
        cocok = re.search(r'^version = "([^"]+)"', isi, re.MULTILINE)
        self.assertIsNotNone(cocok)
        self.assertEqual(dbio.VERSION, cocok.group(1))
        self.assertEqual(dbio.__version__, dbio.VERSION)


if __name__ == "__main__":
    unittest.main()
