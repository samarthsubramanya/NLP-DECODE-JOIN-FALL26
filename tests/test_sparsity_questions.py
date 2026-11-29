"""Sparsity-targeted gold questions, generated from the measured damage only."""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'evals'))
import rebucket_sparse_gold as rb
import sparsity_questions as sq
from test_damage_profile import build

GOLD = [('join', 'How many orders does each customer name have?',
         'SELECT c.name, COUNT(*) FROM orders AS o JOIN customers AS c ON o.customer_id = c.id GROUP BY c.name')]


def value(result):
    v = result['sample_rows'][0][0]
    return float(v['float']) if isinstance(v, dict) else v


def test_questions_from_nulled_keys(tmp_path):
    build(tmp_path / 'o.duckdb')
    build(tmp_path / 'a.duckdb', ['UPDATE shop.customers SET id = NULL WHERE id IN (2, 5)'])
    build(tmp_path / 'b.duckdb', ['UPDATE shop.customers SET id = NULL WHERE id IN (2, 5, 7)'])
    gold = tmp_path / 'gold.jsonl'
    gold.write_text(''.join(json.dumps({'id': i, 'db_id': 'shop', 'question': q, 'sql': s, 'dialect': 'sqlite'}) + '\n'
                            for i, q, s in GOLD))
    databases = tmp_path / 'databases.json'
    databases.write_text(json.dumps([{'db_id': 'shop', 'duckdb_schema': 'shop'}]))
    rb.rebucket(gold, databases, tmp_path / 'o.duckdb', [tmp_path / 'a.duckdb', tmp_path / 'b.duckdb'], tmp_path / 'run')

    report = sq.generate(tmp_path / 'run', n=10, per_db=10)
    rows = {r['template']: r for r in rb.read_jsonl(tmp_path / 'run/sparsity_questions.jsonl')}
    assert report['written'] == len(rows) > 0
    assert {'orphan_count', 'missing_key', 'linked_share', 'linked_average'} <= set(rows)

    orphans = rows['orphan_count']        # each customer has 3 orders
    assert value(orphans['original_result']) == 0
    assert [value(orphans['expected_results'][c]) for c in ('a', 'b')] == [6, 9]
    assert orphans['target']['trap']       # the key itself has NULLs: NOT IN would return 0
    assert 'order records' in orphans['question'] and 'customer' in orphans['question']

    assert [value(rows['missing_key']['expected_results'][c]) for c in ('a', 'b')] == [2, 3]
    assert [value(rows['linked_share']['expected_results'][c]) for c in ('a', 'b')] == [90.0, 85.0]
    assert rows['linked_average']['target']['measure'] == ['orders', 'amount']
    for r in rows.values():
        assert r['subset'] == 'sparsity_targeted' and set(r['expected_results']) == {'a', 'b'}
        assert not any(rb.degenerate(x) for x in r['expected_results'].values())
        assert r['evidence']['a']
