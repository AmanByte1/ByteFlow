import hashlib
import sqlite3
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, main
from unittest.mock import patch
from byteflow.database_readonly import ReadonlySQLite, DatabaseReadError, MAX_ROWS


class TestDatabaseReadonly(TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / "inventory.sqlite"
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("CREATE TABLE products(id INTEGER, name TEXT, price REAL, password TEXT, data BLOB)")
            db.executemany("INSERT INTO products VALUES(?,?,?,?,?)",
                           [(i, "name " + str(i), i / 2, "hidden", b"binary") for i in range(150)])
            db.execute("CREATE VIEW fake AS SELECT * FROM products")
            db.execute("CREATE TABLE credentials(value TEXT)")
            db.execute("CREATE TABLE notes(name TEXT)")
            db.executemany("INSERT INTO notes VALUES(?)", [("a" * 6000,)] * 50)
            db.execute("CREATE TABLE dynamic(name TEXT)")
            db.execute("INSERT INTO dynamic VALUES(?)", (b"binary",))
        self.digest = hashlib.sha256(self.path.read_bytes()).hexdigest()
        self.reader = ReadonlySQLite(self.path)

    def tearDown(self):
        self.assertEqual(hashlib.sha256(self.path.read_bytes()).hexdigest(), self.digest)
        self.assertEqual(sorted(p.name for p in self.path.parent.iterdir() if p.name.startswith("inventory")), ["inventory.sqlite"])

    def test_schema(self):
        schema = {table.name:table for table in self.reader.schema()}
        self.assertIn("products", schema)
        self.assertNotIn("credentials", schema)
        self.assertNotIn("fake", schema)
        self.assertEqual([col.name for col in schema["products"].columns], ["id", "name", "price"])

    def test_parameterized_select(self):
        result = self.reader.select("products", ["id","name"], equals={"id": 4})
        self.assertEqual(result.rows, ((4, "name 4"),))
        result = self.reader.select("products", ["id"], equals={"name":"x' OR 1=1 --"})
        self.assertEqual(result.rows, ())

    def test_row_and_value_bounds(self):
        result = self.reader.select("products", ["id"])
        self.assertEqual(len(result.rows), MAX_ROWS)
        self.assertTrue(result.truncated)
        result = self.reader.select("notes", ["name"], limit=1)
        self.assertEqual(len(result.rows[0][0]), 4096)
        self.assertTrue(result.truncated)

    def test_output_byte_budget_and_dynamic_binary(self):
        result = self.reader.select("notes", ["name"])
        self.assertLess(len(result.rows), 50)
        self.assertTrue(result.truncated)
        self.assertLessEqual(sum(len(repr(list(row)).encode("utf-8")) for row in result.rows), 65536)
        with self.assertRaises(DatabaseReadError):
            self.reader.select("dynamic", ["name"])

    def test_forbidden_identifiers_and_multi_statement(self):
        for table in ("products; DROP TABLE products", "fake", "credentials", "sqlite_schema", "products --"):
            with self.assertRaises(DatabaseReadError):
                self.reader.select(table, ["id"])
        for col in ("*", "password", "data", "load_extension('x')", "id;SELECT 1"):
            with self.assertRaises(DatabaseReadError):
                self.reader.select("products", [col])

    def test_denial_at_authorizer(self):
        for sql in ("INSERT INTO products(id) VALUES(1)", "UPDATE products SET price=0",
                    "DELETE FROM products", "CREATE TABLE another(id INTEGER)",
                    "DROP TABLE products", "ATTACH DATABASE ':memory:' AS other",
                    "PRAGMA query_only=OFF", "PRAGMA journal_mode=WAL",
                    "SELECT load_extension('bad')", "SELECT random()", "SELECT 1; SELECT 2"):
            with self.assertRaises(DatabaseReadError), self.reader._connection() as db:
                db.execute(sql)

    def test_protected_column_direct(self):
        with self.assertRaises(DatabaseReadError), self.reader._connection() as db:
            db.execute("SELECT password FROM products").fetchall()

    def test_invalid_limits(self):
        for n in (True, 0, MAX_ROWS+1, "5"):
            with self.assertRaises(DatabaseReadError):
                self.reader.select("products", ["id"], limit=n)
        with self.assertRaises(DatabaseReadError):
            self.reader.select("products", ["id"], equals={"id": 2**70})
        with self.assertRaises(DatabaseReadError):
            self.reader.select("products", ["id"], equals={"name": "a"*5000})

    def test_progress_timeout(self):
        # Deterministically cross the deadline on a real SELECT, no wall-clock race.
        with patch("byteflow.database_readonly.time.monotonic", side_effect=[0.0]+[100.0]*1000):
            with self.assertRaises(DatabaseReadError), self.reader._connection() as db:
                db.execute("SELECT p.id FROM products p, products q, products r").fetchall()

    def test_link_or_sidecar_refused(self):
        sidecar = Path(str(self.path)+"-wal")
        sidecar.write_bytes(b"x")
        try:
            with self.assertRaises(DatabaseReadError):
                self.reader.schema()
        finally:
            sidecar.unlink()
        link = self.path.parent / "link.sqlite"
        try:
            link.symlink_to(self.path)
        except OSError:
            return
        with self.assertRaises(DatabaseReadError):
            ReadonlySQLite(link)

    def test_profile_refused(self):
        path = self.path.parent / "profile.sqlite"
        path.write_bytes(self.path.read_bytes())
        with self.assertRaises(DatabaseReadError):
            ReadonlySQLite(path)


if __name__ == "__main__":
    main()
