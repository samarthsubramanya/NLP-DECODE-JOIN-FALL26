"""evals/sparsity_sweep.py on a tiny DuckDB file: each mode nulls what it should, and rate 0 changes nothing.

    orders.customer_id (200 rows, 50 distinct) -> customers.customer_id (50 rows, 1..50), the one gold FK.
"""
import sys
from pathlib import Path

import duckdb

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "evals"))
import sparsity_sweep as sw  # noqa: E402

SRC, TGT = ("orders", "customer_id"), ("customers", "customer_id")
GOLD = [{"source": SRC, "target": TGT, "real": frozenset((SRC, TGT)), "real_dir": (SRC, TGT)}]
TABLES = ["customers", "orders"]


def shop(path, fk_name="customer_id"):
    con = duckdb.connect(str(path))
    con.execute(f"""CREATE SCHEMA s;
        CREATE TABLE s.customers AS SELECT i::INTEGER AS customer_id, 'name ' || i AS name FROM range(1, 51) t(i);
        CREATE TABLE s.orders AS SELECT i::INTEGER AS order_id, ((i * 7) % 50 + 1)::INTEGER AS {fk_name},
                                        i * 1.5 AS amount FROM range(1, 201) t(i)""")
    con.close()
    return str(path)


def job(src, mode, rates):
    return {"src": src, "schema": "s", "tables": TABLES, "db": "shop", "gold": GOLD, "mapping": None,
            "use_names": True, "mode": mode, "seed": 0, "rates": rates, "threads": 1}


def nulled_ids(con, table, key, col):
    return {r[0] for r in con.execute(f"SELECT {key} FROM s.{table} WHERE {col} IS NULL").fetchall()}


def test_fk_null_nulls_only_the_source_column(tmp_path):
    changed, also = sw.mode_columns(GOLD, "fk_null")
    assert changed == {"orders": {"customer_id": "customer_id"}} and also == 0
    con = sw.scratch_copy(shop(tmp_path / "a.duckdb"), "s", TABLES, set(changed), tmp_path / "w.duckdb", 1)
    sw.rewrite(con, "s", "orders", changed["orders"], 0.5, 0)
    assert len(nulled_ids(con, "orders", "order_id", "customer_id")) == 100
    kept_values_differ = con.execute(
        "SELECT count(*) FROM s.orders d JOIN _sweep_clean.orders c USING (order_id) "
        "WHERE d.amount <> c.amount OR (d.customer_id IS NOT NULL AND d.customer_id <> c.customer_id)").fetchone()[0]
    assert kept_values_differ == 0
    assert con.execute("SELECT count(*), count(customer_id) FROM s.customers").fetchone() == (50, 50)


def test_pk_null_nulls_one_key_value_and_stage1_drops_the_pair(tmp_path):
    changed, _ = sw.mode_columns(GOLD, "pk_null")
    assert changed == {"customers": {"customer_id": "customer_id"}}
    res = sw.run_job(job(shop(tmp_path / "a.duckdb"), "pk_null", [0.01]))
    assert res["clean"]["stats"]["tp"] == 1                      # found on clean data
    r = res[0.01]
    assert r["nulled"] == {"columns": 1, "also_other_end": 0, "rows": 1}      # ceil(.01 x 50) = one null
    assert r["targets"]["key_like"] == 0 and r["gold_fate"] == {"no pair: target not key-like": 1}
    assert r["kept"] == {"found_clean": 1, "still_found": 0}


def test_rate_zero_reproduces_the_pipeline_on_the_source(tmp_path):
    src = shop(tmp_path / "a.duckdb")
    direct = duckdb.connect(src, read_only=True)
    prof = sw.clean_profile(direct, "s", TABLES, "shop")
    keys, joins = sw.stage2(prof, True)
    expected = sw.grade_db(prof, keys, joins, GOLD, None, "shop")
    direct.close()
    assert sw.run_job(job(src, "fk_null", []))["clean"] == expected

    con = sw.scratch_copy(src, "s", TABLES, {"orders"}, tmp_path / "w.duckdb", 1)
    clean = sw.clean_profile(con, "s", TABLES, "shop")
    sw.rewrite(con, "s", "orders", {"customer_id": "customer_id"}, 0.7, 0)
    sw.rewrite(con, "s", "orders", {"customer_id": "customer_id"}, 0.0, 0)      # rate 0 restores the table
    assert sw.damaged_profile(con, "s", clean, {"orders": ["customer_id"]}) == clean


def test_named_and_obfuscated_copies_lose_the_same_rows(tmp_path):
    named = sw.scratch_copy(shop(tmp_path / "a.duckdb"), "s", TABLES, {"orders"}, tmp_path / "w1.duckdb", 1)
    obf = sw.scratch_copy(shop(tmp_path / "b.duckdb", "col_002"), "s", TABLES, {"orders"}, tmp_path / "w2.duckdb", 1)
    sw.rewrite(named, "s", "orders", {"customer_id": "customer_id"}, 0.3, 0)
    sw.rewrite(obf, "s", "orders", {"col_002": "customer_id"}, 0.3, 0)
    rows = nulled_ids(named, "orders", "order_id", "customer_id")
    assert len(rows) == 60 and rows == nulled_ids(obf, "orders", "order_id", "col_002")
    sw.rewrite(named, "s", "orders", {"customer_id": "customer_id"}, 0.3, 1)
    assert nulled_ids(named, "orders", "order_id", "customer_id") != rows            # another seed, other rows
