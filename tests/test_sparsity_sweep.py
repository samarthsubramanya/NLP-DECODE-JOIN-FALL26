"""evals/sparsity_sweep.py perturb() on a tiny in-memory DuckDB: each null mode nulls what it should, clean changes
nothing, and the rows picked depend only on (rowid, seed), so named and obfuscated copies lose the same rows.

    orders.customer_id (200 rows, 50 distinct) -> customers.customer_id (50 rows, 1..50), the one gold FK.
"""
import sys
from pathlib import Path

import duckdb

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "evals"))
import sparsity_sweep as sw  # noqa: E402

TABLES = ["customers", "orders"]


def shop(fk_name="customer_id"):
    con = duckdb.connect()
    con.execute(f"""CREATE SCHEMA s;
        CREATE TABLE s.customers AS SELECT i::INTEGER AS customer_id, 'name ' || i AS name FROM range(1, 51) t(i);
        CREATE TABLE s.orders AS SELECT i::INTEGER AS order_id, ((i * 7) % 50 + 1)::INTEGER AS {fk_name},
                                        i * 1.5 AS amount FROM range(1, 201) t(i)""")
    return con


def nulled_ids(con, table, key, col):
    return {r[0] for r in con.execute(f"SELECT {key} FROM s.{table} WHERE {col} IS NULL").fetchall()}


def snapshot(con):
    return [con.execute(f"SELECT * FROM s.{t} ORDER BY 1").fetchall() for t in TABLES]


def test_fk_null_nulls_only_the_source_column():
    con = shop()
    sw.perturb(con, "fk_null", 0.5, [("orders", "customer_id")], TABLES, 0)
    assert len(nulled_ids(con, "orders", "order_id", "customer_id")) == 100
    assert con.execute("SELECT count(*) FROM s.orders WHERE amount <> order_id * 1.5 OR "
                       "(customer_id IS NOT NULL AND customer_id <> (order_id * 7) % 50 + 1)").fetchone()[0] == 0
    assert con.execute("SELECT count(*), count(customer_id) FROM s.customers").fetchone() == (50, 50)


def test_pk_null_nulls_at_least_one_key_value():
    con = shop()
    sw.perturb(con, "pk_null", 0.01, [("customers", "customer_id")], TABLES, 0)
    assert len(nulled_ids(con, "customers", "name", "customer_id")) == 1        # max(1, round(.01 x 50))
    assert con.execute("SELECT count(customer_id) FROM s.orders").fetchone()[0] == 200


def test_clean_changes_nothing():
    con = shop()
    before = snapshot(con)
    sw.perturb(con, "clean", 0, [("orders", "customer_id")], TABLES, 0)
    assert snapshot(con) == before


def test_named_and_obfuscated_copies_lose_the_same_rows():
    named, obf = shop(), shop("col_002")
    sw.perturb(named, "fk_null", 0.3, [("orders", "customer_id")], TABLES, 0)
    sw.perturb(obf, "fk_null", 0.3, [("orders", "col_002")], TABLES, 0)
    rows = nulled_ids(named, "orders", "order_id", "customer_id")
    assert len(rows) == 60 and rows == nulled_ids(obf, "orders", "order_id", "col_002")
    other = shop()
    sw.perturb(other, "fk_null", 0.3, [("orders", "customer_id")], TABLES, 1)
    assert nulled_ids(other, "orders", "order_id", "customer_id") != rows          # another seed, other rows
