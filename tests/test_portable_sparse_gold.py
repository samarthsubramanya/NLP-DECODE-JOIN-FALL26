"""Portable NL gold: scope-aware renaming, new conditions, and honest result states."""
import hashlib
import json
import sys
from pathlib import Path

import duckdb
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'evals'))
import observe_sparse_nl_gold as observer
import portable_sparse_gold as portable
import score_sparse_retrieval as scorer
import materialize_sparse_gold as materializer
from build_sparse_nl_gold import freeze


def database(path, obfuscated=False, missing=False):
    with duckdb.connect(str(path)) as con:
        con.execute('CREATE SCHEMA shop')
        con.execute("CREATE TABLE shop.customers AS SELECT * FROM (VALUES (1,'Alice'),(2,'Bob')) t(id,name)")
        con.execute('CREATE TABLE shop.orders AS SELECT * FROM (VALUES (11,1),(12,1),(13,2)) t(id,customer_id)')
        if missing:
            con.execute('UPDATE shop.orders SET customer_id=NULL WHERE id=11')
        columns = portable.schema_columns(con, 'shop')
        if obfuscated:
            for table, cols in columns.items():
                for col, record in cols.items():
                    con.execute(f'ALTER TABLE shop.{table} RENAME COLUMN {col} TO col_{record["position"]:03d}')
    return columns


def question(columns, sql, obfuscated=False, qid='q1'):
    tree = portable.prepare_sql(sql, 'sqlite', columns, 'shop')
    return {'query_id': qid, 'db_id': 'shop', 'category': 'benchmark_nl',
            'question': 'Which customers placed orders?',
            **portable.render_question(tree, columns, 'shop', 'shop', obfuscated)}


def fixture(tmp_path, monkeypatch, error_question=False):
    clean = tmp_path/'clean'
    sparse = tmp_path/'sparse'
    clean.mkdir()
    sparse.mkdir()
    columns = database(clean/'db.duckdb')
    database(sparse/'db.duckdb', missing=True)
    corpus = tmp_path/'gold'
    corpus.mkdir()
    questions = [question(columns, 'SELECT c.name FROM customers c JOIN orders o ON c.id=o.customer_id')]
    if error_question:
        questions.append(question(columns, 'SELECT CAST(c.name AS INT) FROM customers c JOIN orders o ON c.id=o.customer_id', qid='q2'))
    portable.write_jsonl(corpus/'questions.jsonl', questions)
    manifest = {'format': portable.FORMAT, 'dataset': 'shop_stripped', 'questions': len(questions),
                'questions.jsonl_sha256': portable.sha256(corpus/'questions.jsonl'), 'schema': {'shop': columns}}
    portable.write_json(corpus/'manifest.json', manifest)
    worklist = tmp_path/'out/filtered/shop_stripped'
    worklist.mkdir(parents=True)
    portable.write_json(worklist/'databases.json', [{'db_id': 'shop', 'duckdb_schema': 'shop', 'duckdb_file': 'db.duckdb'}])
    monkeypatch.setattr(observer, 'ROOT', tmp_path)
    return corpus, clean, sparse, questions


@pytest.mark.parametrize('provenance_key', ['provenance_manifest', 'gold_manifest'])
def test_observer_reads_source_mask_provenance_separately_from_gold(tmp_path, monkeypatch, provenance_key):
    corpus, _, sparse, _ = fixture(tmp_path, monkeypatch)
    provenance = tmp_path/'input_provenance.json'
    portable.write_json(provenance, {'format': 'sparse_input_provenance_v1', 'databases': [
        {'db_id': 'shop', 'source_columns': [['orders', 'customer_id']],
         'target_columns': [['customers', 'id']]}]})
    portable.write_json(sparse/'condition.json', {
        'sparse_condition': {'dataset': 'shop_stripped', 'mode': 'fk_null', 'rate': .37, 'seed': 999},
        provenance_key: str(provenance)})
    report = observer.observe(corpus, sparse)
    assert report['affected_unknown'] == 0
    assert report['potentially_affected'] == report['questions'] == 1
    assert report['input_provenance'][provenance_key] == str(provenance)


def test_cte_lineage_and_obfuscated_sql_preserve_nl_and_derived_aliases(tmp_path):
    columns = database(tmp_path/'named.duckdb')
    database(tmp_path/'obfuscated.duckdb', obfuscated=True)
    sql = 'WITH purchases AS (SELECT customer_id AS buyer FROM orders) SELECT c.name FROM purchases p JOIN customers c ON p.buyer=c.id'
    named = question(columns, sql)
    obfuscated = question(columns, sql, True)
    assert named['question'] == obfuscated['question']
    assert named['joins_evaluable'] and obfuscated['joins_evaluable']
    assert named['gold_joins'] == [{'source':['customers','id'], 'target':['orders','customer_id']}]
    assert '"p"."buyer"' in obfuscated['gold_sql']
    with duckdb.connect(str(tmp_path/'named.duckdb'), read_only=True) as con:
        a = portable.execute_reference(con, named['gold_sql'])
    with duckdb.connect(str(tmp_path/'obfuscated.duckdb'), read_only=True) as con:
        b = portable.execute_reference(con, obfuscated['gold_sql'])
    assert a['status'] == b['status'] == 'ok'
    assert a['row_count'] == 3 and a['multiset_sha256'] == b['multiset_sha256']


def test_sqlite_string_fallback_preserves_case_and_real_quoted_columns(tmp_path):
    columns = database(tmp_path/'db.duckdb')
    row = question(columns, 'SELECT "name" FROM customers WHERE name="Alice"')
    with duckdb.connect(str(tmp_path/'db.duckdb'), read_only=True) as con:
        assert con.execute(row['gold_sql']).fetchall() == [('Alice',)]


@pytest.mark.parametrize('sql', ['DELETE FROM customers', 'SELECT 1; SELECT 2'])
def test_non_query_and_multiple_statements_are_rejected(tmp_path, sql):
    columns = database(tmp_path/'db.duckdb')
    with pytest.raises(ValueError, match='one read-only query'):
        portable.prepare_sql(sql, 'sqlite', columns, 'shop')


def test_sparse_answers_do_not_change_frozen_questions(tmp_path, monkeypatch):
    corpus, clean, sparse, questions = fixture(tmp_path, monkeypatch)
    before = (corpus/'questions.jsonl').read_bytes()
    first = observer.observe(corpus, clean, out=corpus/'conditions/clean')
    ref = corpus/'conditions/clean'
    second = observer.observe(corpus, sparse, out=corpus/'conditions/sparse', reference=ref)
    assert first['execution_status_counts'] == second['execution_status_counts'] == {'ok':1}
    assert second['changed_from_reference'] == 1
    assert second['affected_unknown'] == 1  # no invented mask for external inputs
    assert (corpus/'questions.jsonl').read_bytes() == before
    assert second['questions.jsonl_sha256'] == hashlib.sha256(before).hexdigest()
    condition = corpus/'conditions/sparse'
    observation = portable.jsonl(condition/'conditions.jsonl')[0]
    prediction = {'question_id':observation['question_id'], 'ranked_tables':questions[0]['gold_tables'],
                  'joins':questions[0]['gold_joins']}
    scores = scorer.evaluate(corpus, [prediction], conditions=condition)
    assert scores['summary']['scores'][15]['tables_and_joins'] == 1
    with pytest.raises(FileExistsError):
        observer.observe(corpus, sparse, out=corpus/'conditions/sparse')


def test_snapshot_answers_execute_sql_retain_failures_and_support_scoring(tmp_path, monkeypatch):
    corpus, clean, sparse, questions = fixture(tmp_path, monkeypatch, error_question=True)
    frozen = (corpus/'questions.jsonl').read_bytes()
    before = portable.sha256(sparse/'db.duckdb')
    observer.observe(corpus, clean, out=corpus/'conditions/clean')
    report = observer.observe(corpus, sparse, reference=corpus/'conditions/clean')
    context = report['input_snapshot']
    assert set(context) == {'dataset', 'snapshot_id'}
    condition = corpus/'conditions/sparse'
    observations = portable.jsonl(condition/'conditions.jsonl')
    assert report['questions'] == report['affected_unknown'] == 2
    assert report['execution_status_counts'] == {'ok': 1, 'error': 1}
    assert observations[0]['expected_result']['row_count'] == 2
    assert report['changed_from_reference'] == 1
    assert all(row['snapshot_id'] == context['snapshot_id'] for row in observations)
    assert all(not {'mode', 'rate', 'seed'} & row.keys() for row in observations)
    predictions = [{'question_id': row['question_id'], 'ranked_tables': question['gold_tables'],
                    'joins': question['gold_joins']} for row, question in zip(observations, questions)]
    scores = scorer.evaluate(corpus, predictions, conditions=condition)
    assert scores['missing_predictions'] == 0
    assert scores['summary']['scores'][15]['tables_and_joins'] == 1
    assert f"snapshot/{context['snapshot_id']}" in scores['groups']
    assert (corpus/'questions.jsonl').read_bytes() == frozen
    assert portable.sha256(sparse/'db.duckdb') == before


def test_different_sparse_copies_get_distinct_condition_ids(tmp_path, monkeypatch):
    corpus, clean, sparse, _ = fixture(tmp_path, monkeypatch)
    first = observer.observe(corpus, clean)
    second = observer.observe(corpus, sparse)
    a = first['input_snapshot']['snapshot_id']
    b = second['input_snapshot']['snapshot_id']
    assert a != b
    first_rows = portable.jsonl(corpus/'conditions/clean/conditions.jsonl')
    second_rows = portable.jsonl(corpus/'conditions/sparse/conditions.jsonl')
    assert first_rows[0]['question_id'] != second_rows[0]['question_id']
    # Identity follows input contents and logical schema, rather than its directory.
    relocated = tmp_path/'relocated'
    relocated.mkdir()
    (relocated/'db.duckdb').write_bytes((sparse/'db.duckdb').read_bytes())
    again = observer.observe(corpus, relocated, out=tmp_path/'relocated_observations')
    assert again['input_snapshot']['snapshot_id'] == b


def test_generator_metadata_does_not_change_answer_identity_or_add_placeholders(tmp_path, monkeypatch):
    corpus, _, sparse, _ = fixture(tmp_path, monkeypatch)
    first = observer.observe(corpus, sparse, out=tmp_path/'without_metadata')
    portable.write_json(sparse/'condition.json', {'sparse_condition': {
        'dataset': 'shop_stripped', 'mode': 'unknown', 'rate': None, 'seed': None}})
    unknown = observer.observe(corpus, sparse, out=tmp_path/'unknown_metadata')
    assert 'perturbation' not in unknown and 'sparse_condition' not in unknown
    portable.write_json(sparse/'condition.json', {'sparse_condition': {
        'dataset': 'shop_stripped', 'mode': 'fk_null', 'rate': .37, 'seed': 999}})
    known = observer.observe(corpus, sparse, out=tmp_path/'known_metadata')
    assert first['input_snapshot'] == unknown['input_snapshot'] == known['input_snapshot']
    assert first['conditions.jsonl_sha256'] == unknown['conditions.jsonl_sha256'] == known['conditions.jsonl_sha256']
    assert known['perturbation'] == {'mode': 'fk_null', 'rate': .37, 'seed': 999}
    portable.write_json(sparse/'condition.json', {'sparse_condition': {'dataset': 'different'}})
    with pytest.raises(ValueError, match='Dataset differs'):
        observer.observe(corpus, sparse, out=tmp_path/'wrong_dataset')


def test_snapshot_scoring_requires_matching_input_snapshot(tmp_path, monkeypatch):
    corpus, _, sparse, questions = fixture(tmp_path, monkeypatch)
    report = observer.observe(corpus, sparse, out=tmp_path/'observations')
    condition = tmp_path/'observations'
    rows = portable.jsonl(condition/'conditions.jsonl')
    prediction = {'question_id': rows[0]['question_id'], 'ranked_tables': questions[0]['gold_tables']}
    graph = {'input_snapshot': report['input_snapshot'],
             'nodes': {'a': {'db_id': 'shop', 'table_name': 'customers', 'column_name': 'id'},
                       'b': {'db_id': 'shop', 'table_name': 'orders', 'column_name': 'customer_id'}},
             'edges': {'j': {'edge_type': 'join', 'node1_id': 'a', 'node2_id': 'b'}}}
    result = scorer.evaluate(corpus, [prediction], graph=graph, conditions=condition)
    assert result['summary']['scores'][15]['tables_and_joins'] == 1
    for wrong in (None, 'another_snapshot'):
        mismatched = {**graph, 'input_snapshot': {**graph['input_snapshot'], 'snapshot_id': wrong}}
        with pytest.raises(ValueError, match='Graph input snapshot does not match'):
            scorer.evaluate(corpus, [prediction], graph=mismatched, conditions=condition)
    rows[0]['snapshot_id'] = 'another_snapshot'
    portable.write_jsonl(condition/'conditions.jsonl', rows)
    portable.write_json(condition/'manifest.json', {
        **report, 'conditions.jsonl_sha256': portable.sha256(condition/'conditions.jsonl')})
    with pytest.raises(ValueError, match='Observation conditions differ'):
        scorer.evaluate(corpus, [prediction], conditions=condition)


def test_observer_command_accepts_inputs_with_no_sparsification_metadata(tmp_path, monkeypatch):
    corpus, _, sparse, _ = fixture(tmp_path, monkeypatch)
    output = tmp_path/'observations'
    monkeypatch.setattr(sys, 'argv', ['observe_sparse_nl_gold.py', '--gold', str(corpus),
                                     '--db-dir', str(sparse), '--out', str(output)])
    observer.main()
    rows = portable.jsonl(output/'conditions.jsonl')
    assert not {'mode', 'rate', 'seed'} & rows[0].keys()
    assert rows[0]['execution_status'] == 'ok'


def test_default_output_uses_sparse_dataset_directory_name(tmp_path, monkeypatch):
    corpus, _, sparse, _ = fixture(tmp_path, monkeypatch)
    report = observer.observe(corpus, sparse)
    assert report['sparse_dataset'] == 'sparse'
    assert (corpus/'conditions/sparse/conditions.jsonl').is_file()
    conventional = tmp_path/'beaver_stripped/fk_null_0.5_s0/databases'
    assert observer.dataset_name(conventional) == 'beaver_stripped__fk_null_0.5_s0'
    with pytest.raises(ValueError, match='Dataset name'):
        observer.observe(corpus, sparse, name='../outside')


def test_batch_shares_gold_and_verifies_completed_outputs_on_resume(tmp_path, monkeypatch):
    corpus, clean, sparse, _ = fixture(tmp_path, monkeypatch)
    frozen = portable.sha256(corpus/'questions.jsonl')
    plan = tmp_path/'inputs.json'
    portable.write_json(plan, {'jobs': [{'gold': str(corpus), 'db_dir': str(directory)}
                                      for directory in (clean, sparse)]})
    report = observer.observe_batch(plan)
    assert report['status'] == 'complete' and len(report['jobs']) == 2
    assert {job['sparse_dataset'] for job in report['jobs']} == {'clean', 'sparse'}
    for name, count in [('clean', 3), ('sparse', 2)]:
        rows = portable.jsonl(corpus/'conditions'/name/'conditions.jsonl')
        assert rows[0]['expected_result']['row_count'] == count
    observer.observe_batch(plan, resume=True)
    assert portable.sha256(corpus/'questions.jsonl') == frozen
    with duckdb.connect(str(sparse/'db.duckdb')) as con:
        con.execute('UPDATE shop.orders SET customer_id=NULL')
    with pytest.raises(ValueError, match='Cannot resume changed inputs'):
        observer.observe_batch(plan, resume=True)


def test_batch_checks_missing_inputs_before_writing_any_answers(tmp_path, monkeypatch):
    corpus, clean, _, _ = fixture(tmp_path, monkeypatch)
    plan = tmp_path/'inputs.json'
    portable.write_json(plan, {'jobs': [{'gold': str(corpus), 'db_dir': str(directory)}
                                      for directory in (clean, tmp_path/'missing')]})
    with pytest.raises(FileNotFoundError, match='Sparse input does not exist'):
        observer.observe_batch(plan)
    assert not (corpus/'conditions').exists()


def test_historical_experiment_observations_remain_readable(tmp_path, monkeypatch):
    corpus, _, sparse, questions = fixture(tmp_path, monkeypatch)
    output = tmp_path/'historical_observations'
    manifest = observer.observe(corpus, sparse, out=output)
    rows = portable.jsonl(output/'conditions.jsonl')
    context = {'dataset': 'shop_stripped', 'mode': 'fk_null', 'rate': .9, 'seed': 0}
    for row in rows:
        del row['snapshot_id']
        row.update(context)
    portable.write_jsonl(output/'conditions.jsonl', rows)
    del manifest['input_snapshot']
    manifest.update(format=portable.FORMAT, sparse_condition=context,
                    **{'conditions.jsonl_sha256': portable.sha256(output/'conditions.jsonl')})
    portable.write_json(output/'manifest.json', manifest)
    predictions = [{'question_id': rows[0]['question_id'], 'ranked_tables': questions[0]['gold_tables'],
                    'joins': questions[0]['gold_joins']}]
    result = scorer.evaluate(corpus, predictions, conditions=output, selection=context)
    assert result['summary']['scores'][15]['tables_and_joins'] == 1
    assert 'condition/fk_null/0.9/s0' in result['groups']


def test_empty_zero_and_errors_are_distinct_and_questions_are_retained(tmp_path, monkeypatch):
    corpus, clean, sparse, _ = fixture(tmp_path, monkeypatch, error_question=True)
    report = observer.observe(corpus, sparse, out=corpus/'conditions/sparse')
    assert report['questions'] == 2 and report['execution_status_counts'] == {'ok':1,'error':1}
    observations = portable.jsonl(corpus/'conditions/sparse/conditions.jsonl')
    assert observations[1]['zero_answer'] is None
    with duckdb.connect() as con:
        empty = portable.execute_reference(con, 'SELECT 1 WHERE FALSE')
        zero = portable.execute_reference(con, 'SELECT COUNT(*) FROM (SELECT 1 WHERE FALSE)')
    assert empty['empty_result'] and not zero['empty_result'] and zero['scalar_zero']


def test_fingerprints_keep_duplicates_and_signal_resource_limits():
    with duckdb.connect() as con:
        a = portable.execute_reference(con, 'SELECT * FROM (VALUES (1),(1),(2)) t(x)')
        b = portable.execute_reference(con, 'SELECT * FROM (VALUES (2),(1),(1)) t(x)')
        c = portable.execute_reference(con, 'SELECT * FROM (VALUES (1),(2)) t(x)')
        limited = portable.execute_reference(con, 'SELECT * FROM range(5)', max_rows=2)
        timeout = portable.execute_reference(con, 'SELECT SUM(a.i*b.i) FROM range(100000000) a(i),range(100000000) b(i)', timeout=.01)
    assert a['multiset_sha256'] == b['multiset_sha256'] != c['multiset_sha256']
    assert a['ordered_sha256'] != b['ordered_sha256']
    assert limited['status'] == 'row_limit_exceeded' and 'multiset_sha256' not in limited
    assert timeout['status'] == 'timeout' and 'empty_result' not in timeout


def test_impact_uses_all_column_references_and_unknown_masks_stay_unknown():
    row = {'column_references':[['orders','customer_id']], 'gold_tables':['shop.orders']}
    assert portable.affected(row, 'fk_null', [('orders','customer_id')])['potentially_affected']
    assert not portable.affected(row, 'pk_null', target_columns=[('orders','id')])['potentially_affected']
    assert portable.affected(row, 'row_sample', tables=['shop.orders'])['potentially_affected']
    assert portable.affected(row, 'fk_null', known=False)['potentially_affected'] is None


def test_incomplete_join_labels_are_excluded_from_joint_metrics(tmp_path):
    columns = database(tmp_path/'db.duckdb')
    row = question(columns, 'SELECT c.name FROM customers c JOIN orders o ON c.id<o.customer_id')
    assert not row['joins_evaluable']
    observation = {'question_id':'q','dataset':'shop_stripped','db_id':'shop','mode':'fk_null','rate':.1,'seed':0,'zero_answer':False}
    result = scorer.score_question(row, observation, {'ranked_tables':row['gold_tables'],'joins':[]}, [15])
    assert result['scores'][15]['all_tables'] == 1
    assert result['scores'][15]['tables_and_joins'] is None


def test_freeze_refuses_changing_existing_question_set(tmp_path):
    manifest = {'dataset':'fixture'}
    freeze(tmp_path, [{'query_id':'fixed'}], [], manifest)
    with pytest.raises(FileExistsError, match='frozen'):
        freeze(tmp_path, [{'query_id':'changed'}], [], manifest)


def test_condition_tampering_and_partial_coverage_are_rejected(tmp_path, monkeypatch):
    corpus, clean, _, _ = fixture(tmp_path, monkeypatch)
    observer.observe(corpus, clean, out=corpus/'conditions/clean')
    condition = corpus/'conditions/clean'
    (condition/'conditions.jsonl').write_text('')
    with pytest.raises(ValueError, match='differs from its manifest'):
        scorer.evaluate(corpus, [], conditions=condition)
    manifest = json.loads((condition/'manifest.json').read_text())
    manifest['conditions.jsonl_sha256'] = portable.sha256(condition/'conditions.jsonl')
    portable.write_json(condition/'manifest.json', manifest)
    with pytest.raises(ValueError, match='retain every frozen question'):
        scorer.evaluate(corpus, [], conditions=condition)


def test_portable_materialization_accepts_unlisted_rate_and_seed(tmp_path, monkeypatch):
    corpus, clean, _, _ = fixture(tmp_path, monkeypatch)
    source = clean/'db.duckdb'
    before = portable.sha256(source)
    manifest = json.loads((corpus/'manifest.json').read_text())
    manifest['databases'] = [{'db_id':'shop', 'schema':'shop', 'source':str(source),
                              'source_bytes':source.stat().st_size,
                              'source_columns':[['orders','customer_id']], 'target_columns':[['customers','id']]}]
    portable.write_json(corpus/'manifest.json', manifest)
    worklist = tmp_path/'out/filtered/shop_stripped/databases.json'
    rows = json.loads(worklist.read_text())
    rows[0]['tables'] = ['customers','orders']
    rows[0]['duckdb_file'] = 'nested/db.duckdb'
    portable.write_json(worklist, rows)
    monkeypatch.setattr(materializer, 'ROOT', tmp_path)
    out = tmp_path/'new_sparse'
    materializer.materialize(corpus, out, 'fk_null', .37, 999)
    with duckdb.connect(str(out/'nested/db.duckdb'), read_only=True) as con:
        assert con.execute('SELECT COUNT(*) FROM shop.orders WHERE customer_id IS NULL').fetchone() == (1,)
    observed = observer.observe(corpus, out)
    assert observed['potentially_affected'] == 1 and observed['execution_status_counts'] == {'ok':1}
    assert portable.sha256(source) == before
