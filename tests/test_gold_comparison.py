import sys
from pathlib import Path

import pytest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'evals'))
from compare_sparse_gold import join_detection,summarize_tables,table_metrics


def test_table_metrics_follow_legacy_fixed_k_and_case_normalization():
    score=table_metrics(['DW.Orders','dw.customers'],['dw.orders'],5)
    assert score['table_precision']==.2
    assert score['table_recall']==.5
    assert score['all_tables']==0
    assert score['table_f1']==pytest.approx(2*.2*.5/(.2+.5))


def test_a_changed_question_cohort_is_not_a_model_improvement():
    old=[{'question':'easy','gold_tables':['db.a']},{'question':'hard','gold_tables':['db.b']}]
    rankings={'easy':['db.a'],'hard':['db.c']}
    before=summarize_tables(old,rankings)
    selected=summarize_tables(old[:1],rankings)
    assert before['table_recall@15']==.5 and selected['table_recall@15']==1
    assert summarize_tables(old[:1],rankings)==selected


def test_f1_is_macro_averaged_over_questions():
    questions=[{'question':'one','gold_tables':['db.a']},
               {'question':'four','gold_tables':['db.a','db.b','db.c','db.d']}]
    result=summarize_tables(questions,{'one':['db.a'],'four':['db.a']})
    expected=(2*.2*1/(.2+1)+2*.2*.25/(.2+.25))/2
    assert result['table_f1@5']==pytest.approx(expected)


def test_join_improvement_counts_missing_joins_on_identical_eligible_questions():
    rows=[{'join_eligible':True,'scores':{'15':{'all_tables':1,'tables_and_joins':1}}},
          {'join_eligible':True,'scores':{'15':{'all_tables':1,'tables_and_joins':0}}},
          {'join_eligible':True,'scores':{'15':{'all_tables':0,'tables_and_joins':0}}},
          {'join_eligible':False,'scores':{'15':{'all_tables':1,'tables_and_joins':None}}}]
    result=join_detection(rows,15)
    assert result['eligible_questions']==3
    assert result['table_complete_but_missing_joins']==1
    assert result['all_tables_rate']==pytest.approx(2/3)
    assert result['joint_success_rate']==pytest.approx(1/3)
    assert result['missing_joins_given_all_tables']==.5
