"""Portable NL/SQL execution, sparse input masks, and joint retrieval correctness."""
import hashlib
import json
import sys
from pathlib import Path

import duckdb
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'evals'))
import sparse_gold_common as common
import portable_sparse_gold as portable
import score_sparse_retrieval as scorer
import materialize_sparse_gold as materializer
from sparse_conditions import POINTS


def shop(path):
    with duckdb.connect(str(path)) as con:
        con.execute('CREATE SCHEMA shop')
        con.execute('CREATE TABLE shop.regions AS SELECT i AS id FROM range(1,4) t(i)')
        con.execute('CREATE TABLE shop.customers AS SELECT i AS id, i AS region_id FROM range(1,4) t(i)')
        con.execute('CREATE TABLE shop.orders AS SELECT i AS id, ((i-1)%3)+1 AS customer_id FROM range(1,13) t(i)')
    db={'db_id':'shop','duckdb_schema':'shop','tables':['regions','customers','orders']}
    rels=[common.relation([(('orders','customer_id'),('customers','id'))],'fixture'),
          common.relation([(('customers','region_id'),('regions','id'))],'fixture')]
    return db,rels


@pytest.mark.parametrize('mode,rate', POINTS)
def test_fixed_nl_sql_matches_across_variants_and_sources_stay_untouched(tmp_path, mode, rate):
    path = tmp_path/'benchmark.duckdb'
    db, rels = shop(path)
    before = portable.sha256(path)
    with duckdb.connect(str(path), read_only=True) as source:
        columns = portable.schema_columns(source, 'shop')
        rels, skipped = common.canonical_relationships(source, 'shop', db['tables'], rels)
        sources, targets = common.perturbation_columns(source, 'shop', rels)
    assert skipped == 0
    audit = {'source_columns': sorted(sources), 'target_columns': sorted(targets)}
    pairs = [
        ('How many purchases have a known customer?',
         'SELECT count(*) FROM orders o JOIN customers c ON o.customer_id=c.id'),
        ('How many purchases have no matching customer?',
         'SELECT count(*) FROM orders o LEFT JOIN customers c ON o.customer_id=c.id WHERE c.id IS NULL'),
        ('How many purchases can be linked to a region?',
         'SELECT count(*) FROM orders o JOIN customers c ON o.customer_id=c.id JOIN regions r ON c.region_id=r.id')]
    variants = []
    for obfuscated in (False, True):
        questions = [{'question': nl, **portable.render_question(
            portable.prepare_sql(sql, 'sqlite', columns, 'shop'), columns, 'shop', 'shop', obfuscated)}
            for nl, sql in pairs]
        frozen = json.dumps(questions, sort_keys=True)
        with duckdb.connect() as con:
            materializer.copy_database(con, path, 'shop', db['tables'], obfuscated, mode, rate, 0, audit)
            answers = [con.execute(row['gold_sql']).fetchone() for row in questions]
            assert con.execute("SELECT count(*) FROM information_schema.columns WHERE table_schema='shop'").fetchone() == (5,)
            customer_id = 'col_002' if obfuscated else 'customer_id'
            if mode == 'clean':
                assert answers == [(12,), (0,), (12,)]
            if mode == 'fk_null' and rate == .9:
                assert answers[0] == (1,) and answers[1] == (11,)
                assert con.execute(f'SELECT count({customer_id}) FROM shop.orders').fetchone() == (1,)
        assert json.dumps(questions, sort_keys=True) == frozen
        variants.append((questions, answers))
    assert [q['question'] for q in variants[0][0]] == [q['question'] for q in variants[1][0]]
    assert variants[0][1] == variants[1][1]
    assert all('col_' in q['gold_sql'] for q in variants[1][0])
    assert portable.sha256(path) == before


def test_composite_relationship_requires_every_key_column(tmp_path):
    path = tmp_path/'composite.duckdb'
    with duckdb.connect(str(path)) as con:
        con.execute('CREATE SCHEMA s')
        con.execute('CREATE TABLE s.child AS SELECT * FROM (VALUES (1,1),(1,2)) t(a,b)')
        con.execute('CREATE TABLE s.parent AS SELECT * FROM (VALUES (1,1)) t(a,b)')
        columns = portable.schema_columns(con, 's')
        sql = 'SELECT count(*) FROM child c JOIN parent p ON c.a=p.a AND c.b=p.b'
        row = portable.render_question(portable.prepare_sql(sql, 'sqlite', columns, 's'), columns, 's', 'db')
        assert con.execute(row['gold_sql']).fetchone() == (1,)
    assert row['joins_evaluable'] and len(row['gold_joins']) == 2
    row.update(db_id='db', category='benchmark_nl')
    _, obs = example()
    prediction = {'ranked_tables': row['gold_tables'], 'joins': row['gold_joins'][:1]}
    assert scorer.score_question(row, obs, prediction, [2])['scores'][2]['tables_and_joins'] == 0
    prediction['joins'] = row['gold_joins']
    assert scorer.score_question(row, obs, prediction, [2])['scores'][2]['tables_and_joins'] == 1


def example():
    q={'db_id':'shop','category':'inner','gold_tables':['shop.orders','shop.customers'],
       'gold_joins':[{'source':['orders','customer_id'],'target':['customers','id']}]}
    obs={'question_id':'test:fk_null:0.9:s0','dataset':'spider_stripped','db_id':'shop',
         'mode':'fk_null','rate':0.9,'seed':0,'zero_answer':True}
    return q,obs


def test_correct_tables_with_wrong_columns_or_no_join_fail_joint_score():
    q,obs=example()
    pred={'ranked_tables':['shop.orders','shop.customers'],'joins':[]}
    scores=scorer.score_question(q,obs,pred,[1,2])['scores']
    assert scores[2]['all_tables']==1 and scores[2]['tables_and_joins']==0
    pred['joins']=[{'source':['orders','id'],'target':['customers','id']}]
    assert scorer.score_question(q,obs,pred,[2])['scores'][2]['tables_and_joins']==0
    pred['joins']=[{'source':['CUSTOMERS','ID'],'target':['ORDERS','CUSTOMER_ID']}]
    scores=scorer.score_question(q,obs,pred,[1,2])['scores']
    assert scores[1]['tables_and_joins']==0
    assert scores[2]['tables_and_joins']==1


def test_joingr_graph_uses_only_join_edges_and_keeps_database_identity():
    graph={'nodes':{'a':{'table_name':'shop.orders','column_name':'customer_id','db_id':'shop'},
                    'b':{'table_name':'shop.customers','column_name':'id','db_id':'shop'},
                    'c':{'table_name':'other.customers','column_name':'id','db_id':'other'}},
           'edges':{'correct':{'node1_id':'a','node2_id':'b','edge_type':'join'},
                    'wrong_db':{'node1_id':'a','node2_id':'c','edge_type':'join'},
                    'intra':{'node1_id':'b','node2_id':'c','edge_type':'intra'}}}
    recovered=scorer.graph_pairs(graph)
    assert len(recovered)==2
    q,obs=example()
    pred={'ranked_tables':q['gold_tables']}
    assert scorer.score_question(q,obs,pred,[5],recovered)['scores'][5]['tables_and_joins']==1
    del graph['edges']['correct']
    assert scorer.score_question(q,obs,pred,[5],scorer.graph_pairs(graph))['scores'][5]['tables_and_joins']==0


def test_missing_predictions_are_failures_and_controls_have_no_join_denominator():
    q,obs=example()
    assert scorer.score_question(q,obs,None,[5])['scores'][5]['tables_and_joins']==0
    q.update(category='missing_reference',gold_tables=['shop.orders'],gold_joins=[])
    result=scorer.score_question(q,obs,{'ranked_tables':['orders'],'joins':[]},[5])['scores'][5]
    assert result['tables_and_joins']==1 and result['required_join_recall'] is None


def test_corpus_scoring_checks_integrity_condition_and_duplicate_ids(tmp_path):
    q,obs=example()
    q.update(query_id='q',question='fixture',gold_sql='SELECT 1')
    obs['query_id']='q'
    manifest={'dataset':'spider_stripped'}
    for name,rows in [('questions.jsonl',[q]),('conditions.jsonl',[obs])]:
        portable.write_jsonl(tmp_path/name,rows)
        manifest[name+'_sha256']=hashlib.sha256((tmp_path/name).read_bytes()).hexdigest()
    (tmp_path/'manifest.json').write_text(json.dumps(manifest))
    pred={'question_id':obs['question_id'],'ranked_tables':q['gold_tables'],'joins':q['gold_joins']}
    result=scorer.evaluate(tmp_path,[pred])
    assert result['summary']['scores'][5]['tables_and_joins']==1
    assert scorer.evaluate(tmp_path,[])['missing_predictions']==1
    with pytest.raises(ValueError,match='Duplicate'):
        scorer.evaluate(tmp_path,[pred,pred])
    with pytest.raises(ValueError,match='outside'):
        scorer.evaluate(tmp_path,[{**pred,'question_id':'wrong-seed'}])
    with pytest.raises(ValueError,match='does not match'):
        scorer.evaluate(tmp_path,[pred],graph={'sparse_condition':{'dataset':'spider_stripped','mode':'clean','rate':0,'seed':0}})
    (tmp_path/'questions.jsonl').write_text('{}\n')
    with pytest.raises(ValueError,match='differs'):
        scorer.evaluate(tmp_path,[pred])
