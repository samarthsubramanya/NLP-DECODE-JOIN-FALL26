"""Grader validation harness: known-correct and known-wrong predictions, four protocols."""
import json
import sys
from pathlib import Path

import duckdb
import sqlglot

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'evals'))
import rebucket_sparse_gold as rb
import validate_grader as vg
from test_rebucket_sparse_gold import setup

SQL = ('SELECT "c"."name" AS "name" FROM "shop"."orders" AS "o" JOIN "shop"."customers" AS "c" '
       'ON "o"."customer_id" = "c"."id" WHERE "c"."tier" = 1 AND "o"."amount" > 3 ORDER BY "c"."name" LIMIT 3')


def test_equivalents_preserve_results_and_mutants_change_them(tmp_path):
    from test_damage_profile import build
    build(tmp_path / 'o.duckdb')
    con = duckdb.connect(str(tmp_path / 'o.duckdb'), read_only=True)
    gold = con.execute(SQL).fetchall()
    kinds = dict(vg.equivalents(SQL))
    assert set(kinds) == {'alias_rename', 'and_reorder', 'eq_swap'}
    assert all(con.execute(s).fetchall() == gold for s in kinds.values())
    tables = rb.schema_columns(con, 'shop')
    found = dict(vg.mutants(SQL, con, tables))
    assert {'drop_join_condition', 'inner_to_left', 'drop_where', 'negate_comparison', 'literal_nonexistent',
            'literal_other_value', 'swap_select_column', 'distinct_toggle', 'order_flip'} <= set(found)
    assert 'LEFT JOIN' in found['inner_to_left'] and 'ON TRUE' in found['drop_join_condition']
    assert con.execute(found['literal_nonexistent']).fetchall() == []
    for sql in found.values():
        sqlglot.parse_one(sql, read='duckdb')   # every mutant is valid SQL


def test_protocols_on_end_to_end_run(tmp_path):
    gold, databases = setup(tmp_path)
    rb.rebucket(gold, databases, tmp_path / 'o.duckdb', [tmp_path / 'a.duckdb', tmp_path / 'b.duckdb'],
                tmp_path / 'run')
    report = vg.validate(tmp_path / 'run', timeout=5)
    assert report['predictions'] > 0
    for protocol in ('C1', 'C3'):
        assert report['originals_only'][protocol]['false_negatives'] == 0   # gold equivalents always match R_s
    assert report['originals_only']['A']['false_negatives'] > 0                # R_o is unreachable on the copy
    assert report['same_items_as_C3']['C3']['ungraded'] == 0
    rows = [json.loads(l) for l in open(tmp_path / 'run/grader_validation/predictions.jsonl')]
    assert {r['label'] for r in rows} == {'correct', 'wrong'}
    # B keeps broken items: when the gold reads a dropped column, no prediction can be credited.
    b_misses = {r['bucket'] for r in rows if r['label'] == 'correct' and r['verdicts']['B'] is False}
    assert b_misses == {'broken'}
