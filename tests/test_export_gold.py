"""Gold export takes only the multi-table questions kept by out/filtered/<dataset>."""
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'evals'))
import export_gold as eg
from test_damage_profile import build


def write_questions(path):
    path.write_text(json.dumps([
        {'question_id': 1, 'db_id': 'shop', 'question': 'Orders per customer?', 'evidence': 'hint',
         'SQL': 'SELECT c.name, COUNT(*) FROM orders o JOIN customers c ON o.customer_id = c.id GROUP BY c.name'},
        {'question_id': 2, 'db_id': 'shop', 'question': 'How many customers?', 'SQL': 'SELECT COUNT(*) FROM customers'},
    ]))


def summary(tmp_path, kept):
    settings = dict(db_file=str(tmp_path / 'o.duckdb'), questions_db_file=None, mapping=None,
                    questions=[str(tmp_path / 'q.json')], sql_field='SQL', db_field='db_id',
                    question_field='question', id_field='question_id', gold_tables_field=None, dialect='sqlite',
                    default_db=None, schema_source='duckdb', min_tables=2, out='unused', dataset='shop')
    folder = tmp_path / 'filtered'
    folder.mkdir(exist_ok=True)
    (folder / 'summary.json').write_text(json.dumps({'settings': settings, 'kept': kept}))
    return folder / 'summary.json'


def test_rerun_keeps_only_multitable_questions(tmp_path, monkeypatch):
    build(tmp_path / 'o.duckdb')
    write_questions(tmp_path / 'q.json')
    import filter_for_multitable_datasets as f
    monkeypatch.setattr(f.Schemas, 'schema', lambda self, db: 'shop')
    monkeypatch.setattr(f.Schemas, 'tables', lambda self, db: {'orders': 'orders', 'customers': 'customers'})
    rows, source = eg.export_filtered(summary(tmp_path, kept=1))
    assert [r['id'] for r in rows] == ['1'] and rows[0]['num_gold_tables'] == 2
    assert rows[0]['evidence'] == 'hint' and rows[0]['dialect'] == 'sqlite'
    assert 're-run' in source


def test_count_mismatch_stops(tmp_path, monkeypatch):
    build(tmp_path / 'o.duckdb')
    write_questions(tmp_path / 'q.json')
    import filter_for_multitable_datasets as f
    monkeypatch.setattr(f.Schemas, 'schema', lambda self, db: 'shop')
    monkeypatch.setattr(f.Schemas, 'tables', lambda self, db: {'orders': 'orders', 'customers': 'customers'})
    with pytest.raises(SystemExit):
        eg.export_filtered(summary(tmp_path, kept=2))


def test_committed_questions_file_is_used(tmp_path):
    path = summary(tmp_path, kept=1)
    (path.parent / 'questions.jsonl').write_text(json.dumps(
        {'question_id': 7, 'db_id': 'shop', 'question': 'q', 'gold_sql': 'SELECT 1', 'dialect': 'sqlite',
         'num_gold_tables': 2, 'extra': {}}) + '\n')
    rows, source = eg.export_filtered(path)
    assert rows[0]['id'] == '7' and source.endswith('questions.jsonl')
