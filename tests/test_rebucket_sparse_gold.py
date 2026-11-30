"""Re-bucketing gold SQL on sparse copies of unknown origin: end to end on a small shop."""
import json
import sys
from pathlib import Path

import duckdb
import sqlglot

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'evals'))
import rebucket_sparse_gold as rb
import sql_results as sr
from test_damage_profile import build

GOLD = [
    ('same', 'How many customers are there?', 'SELECT COUNT(*) FROM customers'),
    ('join', 'How many orders does each customer name have?',
     'SELECT c.name, COUNT(*) FROM orders AS o JOIN customers AS c ON o.customer_id = c.id GROUP BY c.name'),
    ('dropped', 'List customer tiers.', 'SELECT tier FROM customers'),
    ('notin', 'Which customers have no orders?',
     'SELECT name FROM customers WHERE id NOT IN (SELECT customer_id FROM orders)'),
    ('empty', 'What is the name of customer 3?',
     'SELECT c.name FROM customers c JOIN orders o ON o.customer_id = c.id WHERE c.id = 3 LIMIT 1'),
    ('nothing', 'Which customer has id 500?', 'SELECT name FROM customers WHERE id = 500'),
    ('bad', 'Broken.', 'SELECT nope FROM customers'),
]
DAMAGE = ['UPDATE shop.orders SET customer_id = NULL WHERE customer_id = 3',
          'INSERT INTO shop.customers VALUES (21, \'c21\', 0)',
          'ALTER TABLE shop.customers DROP COLUMN tier']


def setup(tmp_path):
    lonely = "INSERT INTO shop.customers VALUES (99, 'c99', 1)"   # a customer with no orders, everywhere
    build(tmp_path / 'o.duckdb', [lonely])
    build(tmp_path / 'a.duckdb', [lonely] + DAMAGE)
    build(tmp_path / 'b.duckdb', [lonely] + DAMAGE + ['UPDATE shop.orders SET amount = 0 WHERE id = 101'])
    gold = tmp_path / 'gold.jsonl'
    gold.write_text(''.join(json.dumps({'id': i, 'db_id': 'shop', 'question': q, 'sql': s, 'dialect': 'sqlite'}) + '\n'
                            for i, q, s in GOLD))
    databases = tmp_path / 'databases.json'
    databases.write_text(json.dumps([{'db_id': 'shop', 'duckdb_schema': 'shop'}]))
    return gold, databases


def test_end_to_end_buckets_without_sparsification_settings(tmp_path):
    gold, databases = setup(tmp_path)
    report = rb.rebucket(gold, databases, tmp_path / 'o.duckdb', [tmp_path / 'a.duckdb', tmp_path / 'b.duckdb'],
                         tmp_path / 'out')
    items = {i['query_id']: i for i in rb.read_jsonl(tmp_path / 'out/items.jsonl')}
    assert items['same']['bucket'] == 'changed_valid'           # a row was added; COUNT(*) has no damaged column
    assert items['join']['bucket'] == 'ambiguous'
    assert 'inner_join_on_damaged' in items['join']['flags']
    assert items['dropped']['bucket'] == 'broken'
    assert items['dropped']['sparse_results']['a']['missing'] == ['customers.tier']
    assert items['notin']['bucket'] == 'ambiguous'               # the NULL empties NOT IN on the copy
    assert items['empty']['bucket'] == 'ambiguous'                # emptied only by the damaged join
    assert items['nothing']['bucket'] == 'degenerate'             # empty on the original too
    assert items['bad']['bucket'] == 'unparseable'
    rewrites = {r['original_query_id']: r for r in rb.read_jsonl(tmp_path / 'out/rewritten.jsonl')}
    assert rewrites['notin']['sql_changed'] and rewrites['notin']['kept']
    assert not rewrites['empty']['kept']                          # still empty after the rewrite
    assert 'Ignore order records with no recorded customer id.' in rewrites['notin']['question']
    assert rewrites['join']['question'].endswith('Only include records that link to a customer with a recorded id. '
                                                 'Exclude records with no recorded customer name.') or \
        rewrites['join']['rules']
    benchmark = rb.read_jsonl(tmp_path / 'out/benchmark.jsonl')
    assert {b['subset'] for b in benchmark} <= {'invariant', 'changed_valid'}   # rewrites left out by default
    assert all(set(b['expected_results']) == {'a', 'b'} for b in benchmark)
    assert report['broken_reasons'] == {'dropped table or column': 2}
    damage = json.loads((tmp_path / 'out/damage.json').read_text())
    assert set(damage) == {'a', 'b'}


def test_prepare_resolves_sqlite_and_lineage():
    con = duckdb.connect()
    con.execute('CREATE SCHEMA s')
    con.execute('CREATE TABLE s."Orders" ("Id" INT, "Customer ID" INT)')
    con.execute('CREATE TABLE s.customers (id INT, name TEXT)')
    tables = sr.schema_columns(con, 's')
    tree = sr.prepare('SELECT c.name FROM Orders o JOIN customers c ON o.`Customer ID` = c.id WHERE c.name = "Bob"',
                      'sqlite', 's', tables)
    columns, read, joins = sr.lineage(tree)
    assert read == {'orders', 'customers'}
    assert joins == {(('customers', 'id'), ('orders', 'customer id'))}
    assert con.execute(tree.sql(dialect='duckdb')).fetchall() == []
    assert "'Bob'" in tree.sql(dialect='duckdb')


def test_articles_and_admission():
    assert rb.a('races') == 'a race' and rb.a('users') == 'a user' and rb.a('atom') == 'an atom'
    assert rb.a('status') == 'a status' and rb.a('categories') == 'a category'
    assert rb.a('trans', {'race'}) == 'a trans' and rb.a('races', {'race'}) == 'a race'
    assert rb.a('drivers', {'race'}) == 'a driver'
    assert not rb.admitted(['invariant', 'degenerate'])
    assert rb.admitted(['invariant', 'degenerate'], partly_degenerate=True)
    assert not rb.admitted(['degenerate', 'degenerate'], partly_degenerate=True)


def test_include_rewritten_admits_kept_rewrites(tmp_path):
    gold, databases = setup(tmp_path)
    rb.rebucket(gold, databases, tmp_path / 'o.duckdb', [tmp_path / 'a.duckdb', tmp_path / 'b.duckdb'],
                tmp_path / 'out', include_rewritten=True)
    kept = {r['query_id'] for r in rb.read_jsonl(tmp_path / 'out/rewritten.jsonl') if r['kept']}
    rewritten = {b['query_id'] for b in rb.read_jsonl(tmp_path / 'out/benchmark.jsonl') if b['subset'] == 'rewritten'}
    assert kept and rewritten == kept


def test_null_tests_are_not_rewritten():
    tree = sqlglot.parse_one('SELECT 1', read='duckdb')
    assert rb.rewrite('q', {'null_test_on_damaged': []}, tree, [], None) is None


def test_orphan_keys_are_worded_as_existing_not_recorded(tmp_path):
    build(tmp_path / 'o.duckdb')
    build(tmp_path / 'a.duckdb', ['UPDATE shop.orders SET customer_id = customer_id + 1000 WHERE id < 110'])
    gold = tmp_path / 'gold.jsonl'
    gold.write_text(json.dumps({'id': 'j', 'db_id': 'shop', 'question': 'How many orders have a customer?',
                                'sql': 'SELECT COUNT(*) FROM orders o JOIN customers c ON o.customer_id = c.id',
                                'dialect': 'sqlite'}) + '\n')
    databases = tmp_path / 'databases.json'
    databases.write_text(json.dumps([{'db_id': 'shop', 'duckdb_schema': 'shop'}]))
    rb.rebucket(gold, databases, tmp_path / 'o.duckdb', [tmp_path / 'a.duckdb'], tmp_path / 'out')
    (row,) = rb.read_jsonl(tmp_path / 'out/rewritten.jsonl')
    assert row['question'].endswith('Only include order records whose customer id matches an existing customer.')
