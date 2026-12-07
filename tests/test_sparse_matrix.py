"""Matrix regressions for promoting portable NL gold to the default folder."""
import json
import sys
from pathlib import Path

import duckdb
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'evals'))
import observe_sparse_nl_gold as observer
import portable_sparse_gold as portable
import run_sparse_matrix as matrix
from score_sparse_retrieval import evaluate


def corpus(root, dataset='shop_stripped'):
    path = root/dataset
    path.mkdir(parents=True)
    # Repeated NL can occur legitimately with different original SQL/IDs.
    rows = [{'query_id':qid, 'db_id':'shop', 'question':'Which customers placed orders?',
             'original_sql':sql, 'category':'benchmark_nl'}
            for qid,sql in [('q1','SELECT 1'),('q2','SELECT 2')]]
    portable.write_jsonl(path/'questions.jsonl', rows)
    portable.write_json(path/'manifest.json', {'format':portable.FORMAT, 'dataset':dataset,
                        'questions':2, 'questions.jsonl_sha256':portable.sha256(path/'questions.jsonl')})
    return path,rows


def test_paired_nl_does_not_require_root_conditions_or_unique_wording(tmp_path):
    for dataset in ('shop_stripped','shop_obfuscated'):
        corpus(tmp_path,dataset)
    assert matrix.paired_questions(['shop_stripped','shop_obfuscated'], tmp_path)
    path = tmp_path/'shop_obfuscated'
    rows = portable.jsonl(path/'questions.jsonl')
    rows[0]['question'] = 'A different question'
    portable.write_jsonl(path/'questions.jsonl',rows)
    manifest=json.loads((path/'manifest.json').read_text())
    manifest['questions.jsonl_sha256']=portable.sha256(path/'questions.jsonl')
    portable.write_json(path/'manifest.json',manifest)
    with pytest.raises(ValueError,match='same underlying questions'):
        matrix.paired_questions(['shop_stripped','shop_obfuscated'], tmp_path)


def test_collect_uses_separate_sql_references_and_detects_changed_input(tmp_path,monkeypatch):
    monkeypatch.setattr(matrix,'ROOT',tmp_path)
    monkeypatch.setattr(observer,'ROOT',tmp_path)
    gold=tmp_path/'out/sparse_filtered/shop_stripped'
    gold.mkdir(parents=True)
    work=tmp_path/'work'
    dbdir=work/'databases'
    dbdir.mkdir(parents=True)
    database=dbdir/'benchmark.duckdb'
    with duckdb.connect(str(database)) as con:
        con.execute('CREATE SCHEMA shop')
        con.execute("CREATE TABLE shop.customers AS SELECT * FROM (VALUES (1,'Alice'),(2,'Bob')) t(id,name)")
        con.execute('CREATE TABLE shop.orders AS SELECT * FROM (VALUES (1,1),(2,1)) t(id,customer_id)')
        schema=portable.schema_columns(con,'shop')
    query=portable.render_question(portable.prepare_sql(
        'SELECT c.name FROM customers c JOIN orders o ON c.id=o.customer_id','sqlite',schema,'shop'),schema,'shop','shop')
    query.update(query_id='q1',db_id='shop',category='benchmark_nl',question='Which customers placed orders?')
    portable.write_jsonl(gold/'questions.jsonl',[query])
    portable.write_json(gold/'manifest.json',{'format':portable.FORMAT,'dataset':'shop_stripped',
        'questions':1,'questions.jsonl_sha256':portable.sha256(gold/'questions.jsonl')})
    worklist=tmp_path/'out/filtered/shop_stripped'
    worklist.mkdir(parents=True)
    portable.write_json(worklist/'databases.json',[{'db_id':'shop','duckdb_schema':'shop','duckdb_file':'benchmark.duckdb'}])
    condition=work/'gold_condition'
    references=observer.observe(gold,dbdir,condition)
    obs=portable.jsonl(condition/'conditions.jsonl')[0]
    context={'dataset':'shop_stripped','mode':'fk_null','rate':.37,'seed':999}
    graph={'sparse_condition':context,'input_snapshot':references['input_snapshot'],'pipeline_config':{'llm':False},
        'nodes':{'a':{'db_id':'shop','table_name':'customers','column_name':'id'},
                 'b':{'db_id':'shop','table_name':'orders','column_name':'customer_id'}},
        'edges':{'join':{'edge_type':'join','node1_id':'a','node2_id':'b'}},
        'table_node_map':{'by_table':{'shop.customers':{},'shop.orders':{}}}}
    prediction={'question_id':obs['question_id'],'ranked_tables':query['gold_tables'], 'encoder':'minilm','method':'merged'}
    scores=evaluate(gold,[prediction],graph=graph,conditions=condition)
    graph_path=work/'graph.json'
    predictions=work/'predictions.jsonl'
    scores_path=work/'scores.json'
    portable.write_json(graph_path,graph)
    portable.write_jsonl(predictions,[prediction])
    portable.write_json(scores_path,scores)
    row=matrix.collect('shop_stripped','fk_null',.37,999,work,scores_path,graph_path,predictions,gold_root=gold.parent)
    assert row['sql_answers_validated']==1 and row['tables_and_joins@15']==1
    assert row['execution_status_counts']=={'ok':1}
    with duckdb.connect(str(database)) as con:
        con.execute('INSERT INTO shop.orders VALUES (3,2)')
    with pytest.raises(ValueError,match='differs from its SQL references'):
        matrix.collect('shop_stripped','fk_null',.37,999,work,scores_path,graph_path,predictions,gold_root=gold.parent)


def test_unavailable_join_scores_do_not_produce_percentage_deltas():
    assert matrix.difference(None,.5) is None
    assert matrix.difference(.5,None) is None
    assert matrix.difference(.75,.5)==25
