"""Compare old and portable BEAVER NL gold on identical saved Stage 1-2b graphs.

Separates question-set composition, common-question label changes, and the extra
join failures revealed by joint scoring. Reuses verified NL rankings and only
runs retrieval for question texts absent from the completed sparse matrix.
"""
import argparse
import csv
import hashlib
import json
import os
import sys
import time
from collections import Counter
from pathlib import Path

import duckdb

from sparse_gold_common import ROOT, local_database, read, stable_id
from build_sparse_nl_gold import inputs
from portable_sparse_gold import jsonl, load_questions, sha256, write_json, write_jsonl

sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT/'src'))
from filter_for_multitable_datasets import tables_in_sql  # noqa: E402


def table_metrics(gold, ranked, k):
    gold = {t.lower() for t in gold}
    ranked = list(dict.fromkeys(t.lower() for t in ranked))
    hits = len(gold & set(ranked[:k]))
    precision = hits/k
    recall = hits/len(gold)
    return {'table_precision': precision, 'table_recall': recall,
            'table_f1': 2*precision*recall/(precision+recall) if precision+recall else 0,
            'all_tables': int(gold <= set(ranked[:k]))}


def summarize_tables(questions, by_text):
    result = {'questions':len(questions)}
    for k in (5,15):
        values = [table_metrics(q['gold_tables'],by_text[q['question']],k) for q in questions]
        for name in ('table_precision','table_recall','table_f1','all_tables'):
            result[f'{name}@{k}'] = sum(v[name] for v in values)/len(values) if values else None
    return result


def join_detection(per_question, k):
    eligible = [r for r in per_question if r.get('join_eligible')]
    tables = sum(r['scores'][str(k)]['all_tables'] for r in eligible)
    joint = sum(r['scores'][str(k)]['tables_and_joins'] for r in eligible)
    assert joint <= tables
    return {'eligible_questions':len(eligible),'table_complete_questions':tables,'joint_complete_questions':joint,
            'table_complete_but_missing_joins':tables-joint,
            'all_tables_rate':tables/len(eligible) if eligible else None,
            'joint_success_rate':joint/len(eligible) if eligible else None,
            'missing_joins_given_all_tables':(tables-joint)/tables if tables else None}


def comparison_summary(rows,detection):
    key=lambda r:tuple(r[k] for k in ('dataset','mode','rate','seed'))
    cohorts={(key(r),r['cohort']):r for r in rows}
    joins={(key(r),r['k']):r for r in detection}
    out=[]
    for row in rows:
        if row['cohort']!='new_sparse_full':continue
        old=cohorts[key(row),'old_filtered_full']
        legacy=cohorts[key(row),'old_harness_full']
        summary={k:row[k] for k in ('dataset','mode','rate','seed')}
        summary.update(old_filtered_questions=old['questions'],new_questions=row['questions'],
                       old_harness_questions=legacy['questions'])
        for k in (5,15):
            for metric in ('table_precision','table_recall','table_f1','all_tables'):
                name=f'{metric}@{k}'
                summary['old_filtered_'+name]=old[name]
                summary['new_'+name]=row[name]
                summary[name+'_cohort_difference_pp']=100*(row[name]-old[name])
            j=joins[key(row),k]
            summary[f'joint_eligible_questions@{k}']=j['eligible_questions']
            summary[f'new_joint_success@{k}']=j['joint_success_rate']
            summary[f'table_complete_but_missing_joins@{k}']=j['table_complete_but_missing_joins']
            summary[f'old_harness_table_recall@{k}']=legacy[f'table_recall@{k}']
        out.append(summary)
    return out


def cohorts(gold):
    """Reconstruct the old filter rather than treating the 54 templates as old NL."""
    manifest,new = load_questions(gold)
    dbs = {d['db_id']:d for d in read(ROOT/'out/filtered/beaver/databases.json')}
    settings = read(ROOT/'out/filtered/beaver/summary.json')['settings']
    canonical = {db:{t.lower():t for t in d['tables']} for db,d in dbs.items()}
    old = []
    with duckdb.connect(str(local_database(settings['db_file'])),read_only=True) as con:
        for row in inputs('beaver',settings,con):
            found = tables_in_sql(row['sql'],row['dialect'])
            tables = [f"{row['db_id']}.{canonical[row['db_id']][t]}" for t in found if t in canonical[row['db_id']]]
            if len(tables)<2:
                continue
            qid = 'beaver:nl:'+stable_id([row['source'],row['source_id'],row['db_id'],row['question'],row['sql']])
            old.append({'query_id':qid,'db_id':row['db_id'],'question':row['question'],
                        'original_sql':row['sql'],'gold_tables':tables,'source_id':row['source_id']})
    assert len(old)==read(ROOT/'out/filtered/beaver/summary.json')['kept']
    by_id = {q['query_id']:q for q in old}
    assert set(q['query_id'] for q in new)<=set(by_id)
    for q in new:
        original = by_id[q['query_id']]
        assert (q['question'],q['original_sql'])==(original['question'],original['original_sql'])
    shared_old = [by_id[q['query_id']] for q in new]
    label_changes = [{'query_id':q['query_id'],'source_id':q['source_id'],'question':q['question'],
                      'old_tables':by_id[q['query_id']]['gold_tables'],'new_tables':q['gold_tables'],
                      'original_sql':q['original_sql']}
                     for q in new if {t.lower() for t in q['gold_tables']}!={t.lower() for t in by_id[q['query_id']]['gold_tables']}]

    harness_path = ROOT.parent/'JoinGR-E656/data/beaver/dw/dev_dw.json'
    harness = []
    for i,q in enumerate(read(harness_path)):
        if len(set(q['gold_tables']))<2:
            continue
        harness.append({'query_id':f'old_harness:{i}','db_id':'dw','question':q['question'],
                        'original_sql':q['sql'],'gold_tables':[t.replace('#sep#','.') for t in q['gold_tables']]})
    new_by_pair = {(q['question'],q['original_sql'].strip()):q for q in new}
    harness_shared = [q for q in harness if (q['question'],q['original_sql'].strip()) in new_by_pair]
    harness_shared_new = [new_by_pair[(q['question'],q['original_sql'].strip())] for q in harness_shared]
    pools = {'old_filtered_full':old,'new_sparse_full':new,
             'old_filtered_on_shared_questions':shared_old,'new_on_shared_questions':new,
             'old_harness_full':harness,'old_harness_on_shared_pairs':harness_shared,
             'new_on_harness_shared_pairs':harness_shared_new,
             'new_dw_only': [q for q in new if q['db_id']=='dw']}
    audit = {'old_filtered_questions':len(old),'new_sparse_questions':len(new),'old_harness_questions':len(harness),
             'new_is_original_filtered_subset':True,'all_new_nl_and_original_sql_unchanged':True,
             'old_filtered_by_database':dict(Counter(q['db_id'] for q in old)),
             'new_by_database':dict(Counter(q['db_id'] for q in new)),
             'excluded_from_old_filtered':len(old)-len(new),
             'old_filtered_common_table_label_changes':label_changes,
             'old_harness_exact_nl_sql_pairs_shared':len(harness_shared),
             'old_harness_question_texts_shared':sum(q['question'] in {n['question'] for n in new} for q in harness),
             'new_sql_bind_coverage':1,'old_filtered_passes_new_sql_bind_and_resolution_checks':len(new)/len(old),
             'join_evaluable_new_questions':manifest['join_evaluable_questions'],
             'original_harness_question_source':str(harness_path),'original_harness_source_sha256':sha256(harness_path),
             'new_questions_sha256':manifest['questions.jsonl_sha256'],
             'cohort_ids':{name:[q['query_id'] for q in rows] for name,rows in pools.items()},
             'notes':['Old actual retrieval evaluation is DW-only; the original filter contains all three BEAVER databases.',
                      'All controlled comparisons use the same full 381-table pool, not the old DW-only 97-table pool.',
                      'Full-cohort score differences are composition effects, not evidence of pipeline improvement.',
                      'Bind/resolution coverage is a selection criterion, not semantic or SQL execution accuracy.']}
    return pools,audit


def model_identity(model):
    import importlib.metadata
    identity={'model':'all-MiniLM-L6-v2','max_seq_length':model.max_seq_length,
              'device':str(model.device),'dtype':str(model[0].auto_model.dtype),
              'revision':getattr(model[0].auto_model.config,'_commit_hash',None),
              'versions':{n:importlib.metadata.version(n) for n in ('torch','transformers','sentence-transformers')}}
    if identity['revision'] is None:
        weights=hashlib.sha256()
        for name,p in model.named_parameters():
            weights.update(name.encode());weights.update(p.detach().cpu().float().numpy().tobytes())
        identity['weights_sha256']=weights.hexdigest()
    return identity


def load_case_rankings(row,new_questions,pools,model,out):
    """Rank only missing NL texts, using the exact saved graph index."""
    import pickle
    import faiss
    from baselines.run import rank_merged,search
    from sparse_retrieval_cache import GraphScores

    graph_path=ROOT/row['graph_path']
    graph=read(graph_path)
    assert graph['pipeline_config']['llm'] is False
    assert graph['sparse_condition']=={k:row[k] for k in ('dataset','mode','rate','seed')}
    work=ROOT/row['work_directory']
    tag=work.name
    predictions={p['question_id']:p for p in jsonl(ROOT/row['predictions_path'])}
    by_text={}
    observations = {r['query_id']: r for r in jsonl(work/'gold_condition/conditions.jsonl')}
    for q in new_questions:
        p=predictions[observations[q['query_id']]['question_id']]
        assert p['encoder']=='minilm' and p['method']=='merged'
        if q['question'] in by_text:
            assert by_text[q['question']]==p['ranked_tables']
        by_text[q['question']]=p['ranked_tables']
    texts=sorted({q['question'] for rows in pools.values() for q in rows}-set(by_text))
    case_out=out/'cases'/row['dataset']/tag
    case_out.mkdir(parents=True,exist_ok=True)
    cache_path=case_out/'additional_rankings.jsonl'
    meta_path=case_out/'additional_rankings.meta.json'
    signature={'graph_sha256':sha256(graph_path),'new_predictions_sha256':sha256(ROOT/row['predictions_path']),
               'missing_texts_sha256':hashlib.sha256(json.dumps(texts,ensure_ascii=False).encode()).hexdigest(),
               'encoder':'minilm','method':'merged','model_identity':model.identity}
    if meta_path.exists() and cache_path.exists() and read(meta_path)==signature:
        additional=jsonl(cache_path)
        assert {r['question'] for r in additional}==set(texts)
    else:
        candidates=list((work/'workspace/artifacts/embeddings/beaver').glob('*/minilm/node_ids.json'))
        assert len(candidates)==1,(row['dataset'],tag,candidates)
        emb=candidates[0].parent
        assert emb.parent.name.endswith('__'+signature['graph_sha256'][:12])
        node_ids=read(emb/'node_ids.json')
        assert set(node_ids)==set(graph['nodes'])
        ctx={'node_ids':node_ids,'node_emb':pickle.loads((emb/'node_emb_by_id.pkl').read_bytes()),
             'edge_emb':pickle.loads((emb/'edge_emb_by_id.pkl').read_bytes()),
             'index':faiss.read_index(str(emb/'node_index.faiss')),'tnm':graph['table_node_map'],
             'node_to_edges':graph['node_to_edges'],'edge_to_nodes':graph['edge_to_nodes']}
        additional=[]
        start=time.monotonic()
        with GraphScores(search) as cache:
            for i,text in enumerate(texts,1):
                cache.begin_query()
                ranked=rank_merged(text,model,ctx)
                additional.append({'question':text,'ranked_tables':ranked})
                if i%500==0:print(f"{row['dataset']}/{tag}: additional NL {i}/{len(texts)} in {time.monotonic()-start:.1f}s",flush=True)
        write_jsonl(cache_path,additional)
        write_json(meta_path,signature)
    by_text.update({r['question']:r['ranked_tables'] for r in additional})
    return by_text,len(texts)


def compare(args):
    args.out.mkdir(parents=True,exist_ok=True)
    pools,audit=cohorts(ROOT/'out/sparse_filtered/beaver_stripped')
    write_json(args.out/'corpus_audit.json',audit)
    source=read(args.matrix/'comparison.json')
    assert source['status']=='complete' and len(source['rows'])==12
    assert read(args.matrix/'validation.json')['status']=='complete'
    from sentence_transformers import SentenceTransformer
    from sparse_retrieval_cache import QueryEncoder
    encoder=SentenceTransformer('all-MiniLM-L6-v2')
    identity=model_identity(encoder)
    model=QueryEncoder(encoder,ROOT/'out/query_cache',identity)
    model.identity=identity
    rows=[]
    detection=[]
    matched=[]
    additional_count=0
    for case in source['rows']:
        _,new=load_questions(ROOT/'out/sparse_filtered'/case['dataset'])
        assert [(q['query_id'],q['question'],q['original_sql']) for q in new]==[
            (q['query_id'],q['question'],q['original_sql']) for q in pools['new_sparse_full']]
        rankings,additional=load_case_rankings(case,new,pools,model,args.out)
        additional_count+=additional
        condition={k:case[k] for k in ('dataset','mode','rate','seed')}
        summaries={}
        for name,questions in pools.items():
            metrics=summarize_tables(questions,rankings)
            summaries[name]=metrics
            rows.append({**condition,'cohort':name,'retrieval_pool_tables':case['tables'],**metrics})
        for k in (5,15):
            assert abs(summaries['new_sparse_full'][f'table_recall@{k}']-case[f'table_recall@{k}'])<1e-12
            assert abs(summaries['new_sparse_full'][f'all_tables@{k}']-case[f'all_tables@{k}'])<1e-12
        original_scores=read(ROOT/case['scores_path'])
        for k in (5,15):
            detection.append({**condition,'k':k,**join_detection(original_scores['per_question'],k)})
        for label,old_name,new_name in [('filtered_shared','old_filtered_on_shared_questions','new_on_shared_questions'),
                                        ('harness_shared','old_harness_on_shared_pairs','new_on_harness_shared_pairs')]:
            old_metrics=summaries[old_name];new_metrics=summaries[new_name]
            matched.append({**condition,'comparison':label,'questions':old_metrics['questions'],
                **{metric+'_new_minus_old_pp':100*(new_metrics[metric]-old_metrics[metric])
                   for metric in old_metrics if metric!='questions'}})
        print(f"{case['dataset']}/{case['mode']}/{case['rate']}: compared old/new, {additional} extra NL texts",flush=True)
    baselines={(r['dataset'],r['cohort']):r for r in rows if r['mode']=='clean'}
    for row in rows:
        baseline=baselines[row['dataset'],row['cohort']]
        for metric in ('table_precision','table_recall','table_f1','all_tables'):
            for k in (5,15):
                name=f'{metric}@{k}'
                row[name+'_delta_clean_pp']=100*(row[name]-baseline[name])
    summary=comparison_summary(rows,detection)
    report={'status':'complete','pipeline_changed':False,'seed':0,'encoder':'minilm','method':'merged',
            'controlled_retrieval_pool_tables':381,'cases':12,'table_comparisons':rows,
            'matched_question_differences':matched,'join_metric_detection':detection,
            'additional_unique_text_rankings':additional_count,'corpus_audit':'corpus_audit.json',
            'old_vs_new_summary':summary,
            'source_comparison_sha256':sha256(args.matrix/'comparison.json'),
            'notes':audit['notes']+['Old table precision/recall/F1/perfect-recall formulas are applied to both cohorts.',
                'Joint scoring is an added evaluation capability; no claim of pipeline improvement is made.',
                'Table-complete but missing-join counts use the same fixed 1997 questions and predictions.',
                'No model training, new pipeline inference, or LLM calls were used. Existing graph indices were reused.']}
    write_json(args.out/'comparison.json',report)
    for filename,values in [('table_metrics.csv',rows),('matched_question_differences.csv',matched),
                            ('join_detection.csv',detection),('old_vs_new_summary.csv',summary)]:
        with (args.out/filename).open('w',newline='') as f:
            writer=csv.DictWriter(f,fieldnames=list(values[0]));writer.writeheader();writer.writerows(values)
    print(f'Comparison saved: {args.out}',flush=True)


def main():
    for name,value in {'HF_HUB_OFFLINE':'1','TRANSFORMERS_OFFLINE':'1','OMP_NUM_THREADS':'4',
                       'TOKENIZERS_PARALLELISM':'false','DNNL_PRIMITIVE_CACHE_CAPACITY':'16',
                       'LRU_CACHE_CAPACITY':'16','MKL_DISABLE_FAST_MM':'1'}.items():
        os.environ.setdefault(name,value)
    ap=argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--matrix',type=Path,default=ROOT/'out/eval/sparsity/beaver_nl_matrix_s0')
    ap.add_argument('--out',type=Path,default=ROOT/'out/eval/sparsity/beaver_old_vs_sparse_gold_s0')
    args=ap.parse_args()
    compare(args)


if __name__=='__main__':
    main()
