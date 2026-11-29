"""Damage profile: measured from the data only, robust to reordering and dropped columns."""
import sys
from pathlib import Path

import duckdb

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'evals'))
import damage_profile as dp


def build(path, damage=None):
    with duckdb.connect(str(path)) as con:
        con.execute('CREATE SCHEMA shop')
        con.execute("CREATE TABLE shop.customers AS SELECT i AS id, 'c' || i AS name, i % 3 AS tier "
                    "FROM range(1, 21) t(i)")
        con.execute('CREATE TABLE shop.orders AS SELECT 100 + i AS id, 1 + i % 20 AS customer_id, '
                    '(i % 7) * 1.5 AS amount FROM range(60) t(i)')
        for statement in damage or []:
            con.execute(statement)


def profile(tmp_path, damage, joins=()):
    build(tmp_path / 'o.duckdb')
    build(tmp_path / 's.duckdb', damage)
    return dp.profile(tmp_path / 'o.duckdb', tmp_path / 's.duckdb', {'shop': 'shop'}, joins)


def table(result, name):
    return next(t for t in result['databases']['shop']['tables'] if t['table'] == name)


def test_identical_copy_has_no_damage(tmp_path):
    result = profile(tmp_path, [])
    assert dp.summary(result) == []
    assert table(result, 'orders')['alignment']['method'] == 'key'


def test_nulls_changes_drops_and_lost_rows(tmp_path):
    result = profile(tmp_path, [
        'UPDATE shop.orders SET customer_id = NULL WHERE id < 105',          # 5 NULLs added
        'UPDATE shop.orders SET amount = amount + 1 WHERE id BETWEEN 110 AND 112',   # 3 values changed
        'ALTER TABLE shop.customers DROP COLUMN tier',
        'DELETE FROM shop.customers WHERE id > 18'])
    orders, customers = table(result, 'orders'), table(result, 'customers')
    assert orders['damaged_columns']['customer_id']['nulls_added'] == 5
    assert orders['damaged_columns']['amount']['values_changed'] == 3
    assert 'id' not in orders['damaged_columns']
    assert customers['dropped_columns'] == ['tier'] and customers['rows_lost'] == 2
    damage = dp.Damage([result])
    assert damage.column('shop', 'customers', 'tier') and ('shop', 'customers') in damage.reduced


def test_nulled_key_aligns_on_another_unique_column(tmp_path):
    # id is nulled, but name is also unique in the original: a natural key pairs every row.
    result = profile(tmp_path, ['UPDATE shop.customers SET id = NULL WHERE id <= 6'])
    customers = table(result, 'customers')
    assert customers['alignment'] == {'method': 'key', 'key': 'name', 'aligned_rows': 20}
    assert customers['damaged_columns']['id']['nulls_added'] == 6


def test_nulled_only_key_falls_back_to_rowid_alignment(tmp_path):
    # orders.id is the only unique column: once nulled, position pairs more rows than the key.
    result = profile(tmp_path, ['UPDATE shop.orders SET id = NULL WHERE id < 106'])
    orders = table(result, 'orders')
    assert orders['alignment']['method'] == 'rowid'
    assert orders['damaged_columns']['id']['nulls_added'] == 6
    assert set(orders['damaged_columns']) == {'id'}


def test_reordered_copy_aligns_by_key(tmp_path):
    result = profile(tmp_path, ['CREATE TABLE shop.tmp AS SELECT * FROM shop.orders ORDER BY id DESC',
                                'DROP TABLE shop.orders', 'ALTER TABLE shop.tmp RENAME TO orders'])
    assert table(result, 'orders')['alignment']['method'] == 'key'
    assert dp.summary(result) == []


def test_orphan_keys_damage_the_join(tmp_path):
    pair = ('shop', (('customers', 'id'), ('orders', 'customer_id')))
    result = profile(tmp_path, ['UPDATE shop.orders SET customer_id = customer_id + 1000 WHERE id < 103'], [pair])
    join = result['joins'][0]
    assert join['orphans_original'] == [0, 0] and join['orphans_sparse'][1] == 3 and join['damaged']
    assert dp.Damage([result]).join('shop', ('orders', 'customer_id'), ('customers', 'id'))
