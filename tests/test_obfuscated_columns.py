"""Obfuscated copies (columns renamed col_NNN by position) give the same gold as copies with real names."""
import json
import sys
from pathlib import Path

import duckdb

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'evals'))
import rebucket_sparse_gold as rb
import sparsity_questions as sq
import sql_results as sr
import validate_grader as vg
from test_damage_profile import build
from test_rebucket_sparse_gold import GOLD

COLUMNS = {'customers': ['id', 'name', 'tier'], 'orders': ['id', 'customer_id', 'amount']}
LONELY = "INSERT INTO shop.customers VALUES (99, 'c99', 1)"


def obfuscate(path):
    with duckdb.connect(str(path)) as con:
        for table, columns in COLUMNS.items():
            for i, c in enumerate(columns, 1):
                con.execute(f'ALTER TABLE shop.{table} RENAME COLUMN {c} TO col_{i:03d}')


def damaged(path, names, extra=()):
    """The DAMAGE of test_rebucket_sparse_gold, written with real names or col_NNN."""
    n = (lambda t, c: c) if names == 'real' else (lambda t, c: f'col_{COLUMNS[t].index(c) + 1:03d}')
    build(path, [LONELY])
    if names != 'real':
        obfuscate(path)
    with duckdb.connect(str(path)) as con:
        con.execute(f'UPDATE shop.orders SET {n("orders", "customer_id")} = NULL WHERE {n("orders", "customer_id")} = 3')
        con.execute("INSERT INTO shop.customers VALUES (21, 'c21', 0)")
        con.execute(f'ALTER TABLE shop.customers DROP COLUMN {n("customers", "tier")}')
        con.execute(f'UPDATE shop.customers SET {n("customers", "id")} = NULL WHERE {n("customers", "id")} = 7')
        for statement in extra:
            con.execute(statement.format(amount=n('orders', 'amount'), id=n('orders', 'id')))


def write_inputs(folder):
    gold = folder / 'gold.jsonl'
    gold.write_text(''.join(json.dumps({'id': i, 'db_id': 'shop', 'question': q, 'sql': s, 'dialect': 'sqlite'}) + '\n'
                            for i, q, s in GOLD))
    databases = folder / 'databases.json'
    databases.write_text(json.dumps([{'db_id': 'shop', 'duckdb_schema': 'shop'}]))
    return gold, databases


def run(tmp_path, names, obfuscated_original=False):
    folder = tmp_path / names
    folder.mkdir()
    build(folder / 'o.duckdb', [LONELY])
    if obfuscated_original:
        obfuscate(folder / 'o.duckdb')
        build(folder / 'ref.duckdb', [LONELY])
    damaged(folder / 'a.duckdb', names)
    damaged(folder / 'b.duckdb', names, ['UPDATE shop.orders SET {amount} = 0 WHERE {id} = 101'])
    gold, databases = write_inputs(folder)
    rb.rebucket(gold, databases, folder / 'o.duckdb', [folder / 'a.duckdb', folder / 'b.duckdb'], folder / 'run',
                reference_db=folder / 'ref.duckdb' if obfuscated_original else None)
    return folder / 'run'


def strip(row):
    return {k: v for k, v in row.items() if k not in ('provenance', 'gold_sql_on_copy')}


def results(row):
    keep = ('status', 'row_count', 'multiset_sha256', 'ordered_sha256', 'missing')
    return {c: {k: r.get(k) for k in keep} for c, r in row.get('sparse_results', {}).items()}


def test_translate_handles_aliases_subqueries_and_correlation():
    con = duckdb.connect()
    con.execute('CREATE SCHEMA s')
    con.execute('CREATE TABLE s.t (id INT, v INT)')
    con.execute('CREATE TABLE s.u (id INT, t_id INT)')
    real = sr.schema_columns(con, 's')
    con.execute('INSERT INTO s.t VALUES (1, 10), (2, 20), (3, 30)')
    con.execute('INSERT INTO s.u VALUES (1, 1), (2, 1), (3, 2)')
    queries = ['SELECT x.v, COUNT(*) FROM t AS x JOIN u ON u.t_id = x.id GROUP BY x.v ORDER BY x.v',
               'SELECT v FROM (SELECT id, v FROM t WHERE v > 10) AS sub WHERE sub.id < 3',
               'SELECT id FROM t WHERE NOT EXISTS (SELECT 1 FROM u WHERE u.t_id = t.id)',
               'WITH c AS (SELECT t_id FROM u) SELECT COUNT(*) FROM c JOIN t ON t.id = c.t_id']
    expected = [con.execute(sr.prepare(q, 'sqlite', 's', real).sql(dialect='duckdb')).fetchall() for q in queries]
    for table, columns in (('t', ['id', 'v']), ('u', ['id', 't_id'])):
        for i, c in enumerate(columns, 1):
            con.execute(f'ALTER TABLE s.{table} RENAME COLUMN {c} TO col_{i:03d}')
    names = sr.Names(con, {'db': 's'}, {'db': real})
    assert names.renamed_columns() == 4
    assert names.tables['db']['u']['columns']['t_id'][0] == 'col_002'
    for q, want in zip(queries, expected):
        sql = names.sql(sr.prepare(q, 'sqlite', 's', real).sql(dialect='duckdb'), 'db')
        assert con.execute(sql).fetchall() == want   # real names no longer exist in this file


def test_obfuscated_copies_match_real_name_copies(tmp_path):
    plain, obf = run(tmp_path, 'real'), run(tmp_path, 'obfuscated')
    for name in ('items.jsonl', 'benchmark.jsonl', 'rewritten.jsonl'):
        a = {r['query_id']: r for r in rb.read_jsonl(plain / name)}
        b = {r['query_id']: r for r in rb.read_jsonl(obf / name)}
        assert set(a) == set(b)
        for q in a:
            assert a[q].get('buckets') == b[q].get('buckets'), (name, q)
            assert results(a[q]) == results(b[q]), (name, q)
    items = {r['query_id']: r for r in rb.read_jsonl(obf / 'items.jsonl')}
    assert items['dropped']['sparse_results']['a']['missing'] == ['customers.tier']   # dropped col_003 = tier
    bench = rb.read_jsonl(obf / 'benchmark.jsonl')
    assert bench and all('col_0' in b['gold_sql_on_copy']['a'] for b in bench)
    manifest = json.loads((obf / 'manifest.json').read_text())
    assert manifest['renamed_columns']['a'] == 5 and manifest['renamed_columns']['o'] == 0
    damage_a = json.loads((obf / 'damage.json').read_text())['a']
    damage_p = json.loads((plain / 'damage.json').read_text())['a']
    assert damage_a == damage_p                                     # profiled under real names

    va, vb = vg.validate(plain, timeout=5), vg.validate(obf, timeout=5)
    assert 'with_rewrites' not in va                                # rewrites are not in the gold
    assert va['originals_only'] == vb['originals_only']
    sa, sb = sq.generate(plain, per_db=10), sq.generate(obf, per_db=10)
    assert sa['written'] == sb['written'] > 0
    qa = rb.read_jsonl(plain / 'sparsity_questions.jsonl')
    qb = rb.read_jsonl(obf / 'sparsity_questions.jsonl')
    assert [r['question'] for r in qa] == [r['question'] for r in qb]
    assert [r['expected_results'] for r in qa] == [r['expected_results'] for r in qb]


def test_obfuscated_original_with_reference(tmp_path):
    plain, obf = run(tmp_path, 'real'), run(tmp_path, 'both', obfuscated_original=True)
    a = {r['query_id']: r for r in rb.read_jsonl(plain / 'items.jsonl')}
    b = {r['query_id']: r for r in rb.read_jsonl(obf / 'items.jsonl')}
    for q in a:
        assert a[q].get('buckets') == b[q].get('buckets'), q
