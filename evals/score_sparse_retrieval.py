"""Grade ranked tables AND required join-column pairs for a sparse gold corpus.

Predictions are JSONL: {question_id, ranked_tables, joins: [{source: [table,
column], target: [table, column]}]}. A JoinGR graph with a matching input_snapshot
may replace per-prediction joins. Joins describe recovered schema edges, not an
executed SQL plan. Join operators and generated-SQL execution are outside these metrics.
"""
import argparse
import hashlib
import json
from collections import defaultdict
from pathlib import Path

from sparse_gold_common import answer_context

def jsonl(path):
    return [json.loads(line) for line in Path(path).read_text().splitlines() if line.strip()]


def table_name(value, db):
    value, db = value.lower(), db.lower()
    return value if value.startswith(db + '.') else db + '.' + value


def endpoint(value, db):
    if isinstance(value, dict):
        value = [value['table'], value['column']]
    if len(value) != 2 or not all(isinstance(x, str) and x for x in value):
        raise ValueError(f"Invalid join endpoint: {value!r}")
    return table_name(value[0], db), value[1].lower()


def join_pairs(edges, db):
    return {frozenset((endpoint(e['source'], db), endpoint(e['target'], db))) for e in edges}


def graph_pairs(graph):
    out = set()
    for e in graph['edges'].values():
        if e.get('edge_type') != 'join':
            continue
        ends = []
        for key in ('node1_id', 'node2_id'):
            node = graph['nodes'][e[key]]
            ends.append(endpoint([node['table_name'],node['column_name']], node['db_id']))
        out.add(frozenset(ends))
    return out


def score_question(question, observation, prediction, ks, recovered=None):
    db = question['db_id']
    gold_tables = {table_name(t, db) for t in question['gold_tables']}
    required = join_pairs(question['gold_joins'], db)
    prediction = prediction or {'ranked_tables': [], 'joins': []}
    if recovered is None:
        if 'joins' not in prediction:
            raise ValueError("Supply per-prediction joins (an empty list is allowed), or --graph")
        recovered = join_pairs(prediction['joins'], db)
    # Deduplicate before applying k, keeping the first occurrence.
    ranked = list(dict.fromkeys(table_name(t, db) for t in prediction['ranked_tables']))
    out = {k: observation[k] for k in ('question_id','dataset','db_id','zero_answer')}
    out.update({k: observation[k] for k in ('snapshot_id','mode','rate','seed') if k in observation})
    out['category'] = question['category']
    join_eligible = question.get('joins_evaluable', True)
    if 'execution_status' in observation:
        out['execution_status'] = observation['execution_status']
        out['potentially_affected'] = observation.get('impact', {}).get('potentially_affected')
        out['join_eligible'] = join_eligible
    out['scores'] = {}
    for k in ks:
        retrieved = set(ranked[:k])
        available = {edge for edge in recovered if all(t in retrieved for t,c in edge)}
        found = len(required & available)
        tables_ok = gold_tables <= retrieved
        joins_ok = required <= available
        out['scores'][k] = {'table_recall': len(gold_tables & retrieved)/len(gold_tables),
                            'all_tables': int(tables_ok),
                            'required_join_recall': found/len(required) if required and join_eligible else None,
                            'all_required_joins': int(joins_ok) if required and join_eligible else None,
                            'tables_and_joins': int(tables_ok and joins_ok) if join_eligible else None}
    return out


def summarize(rows, ks):
    summary = {'questions': len(rows), 'join_questions': sum(r['category']!='missing_reference' for r in rows),
               'scores': {}}
    if any('join_eligible' in r for r in rows):
        summary['join_evaluable_questions'] = sum(r.get('join_eligible', True) for r in rows)
    for k in ks:
        metrics = {}
        for name in ('table_recall','all_tables','required_join_recall','all_required_joins','tables_and_joins'):
            values = [r['scores'][k][name] for r in rows if r['scores'][k][name] is not None]
            metrics[name] = sum(values)/len(values) if values else None
        summary['scores'][k] = metrics
    return summary


def evaluate(corpus, predictions, ks=(5,15), graph=None, selection=None, conditions=None):
    corpus = Path(corpus)
    manifest = json.loads((corpus/'manifest.json').read_text())
    portable = manifest.get('format') == 'portable_sparse_nl_v1'
    for filename in (('questions.jsonl',) if portable else ('questions.jsonl','conditions.jsonl')):
        if hashlib.sha256((corpus/filename).read_bytes()).hexdigest() != manifest[filename+'_sha256']:
            raise ValueError(f"{filename} differs from its manifest; rebuild the corpus")
    questions = {r['query_id']: r for r in jsonl(corpus/'questions.jsonl')}
    snapshot_answers = False
    provenance = {}
    if portable:
        if conditions is None:
            raise ValueError('Portable NL gold requires a separate --conditions directory or JSONL file')
        path = Path(conditions)
        path = path/'conditions.jsonl' if path.is_dir() else path
        observed = json.loads((path.parent/'manifest.json').read_text())
        if (observed.get('questions.jsonl_sha256') != manifest['questions.jsonl_sha256']
                or observed.get('dataset') != manifest['dataset']):
            raise ValueError('Conditions do not match the frozen question set and dataset')
        if hashlib.sha256(path.read_bytes()).hexdigest() != observed['conditions.jsonl_sha256']:
            raise ValueError('conditions.jsonl differs from its manifest')
        observations = jsonl(path)
        if len(observations) != len(questions) or {r['query_id'] for r in observations} != set(questions):
            raise ValueError('Conditions must retain every frozen question exactly once')
        if len({r['question_id'] for r in observations}) != len(observations):
            raise ValueError('Duplicate condition question IDs')
        snapshot_answers = 'input_snapshot' in observed
        context = answer_context(observed)
        provenance = observed.get('perturbation', {})
        fields = ('dataset','snapshot_id') if snapshot_answers else ('dataset','mode','rate','seed')
        if snapshot_answers and not context.get('snapshot_id'):
            raise ValueError('Observation manifest must identify its input snapshot')
        if context.get('dataset') != manifest['dataset']:
            raise ValueError('Observation dataset differs from the frozen gold')
        if any(any(k not in r or r[k] != context[k] for k in fields) for r in observations):
            raise ValueError('Observation conditions differ from their manifest')
        if 'snapshot_id' in context and any(r.get('snapshot_id') != context['snapshot_id'] for r in observations):
            raise ValueError('Observation input snapshots differ from their manifest')
    else:
        observations = jsonl(corpus/'conditions.jsonl')
    selection = selection or {}
    observations = [r for r in observations if all(r.get(k, provenance.get(k))==v for k,v in selection.items())]
    if not observations:
        raise ValueError("No conditions match the selection")
    expected = {r['question_id'] for r in observations}
    by_id = {}
    for prediction in predictions:
        key = prediction['question_id']
        if key not in expected:
            raise ValueError(f"Prediction is outside the selected gold conditions: {key}")
        if key in by_id:
            raise ValueError(f"Duplicate prediction: {key}")
        by_id[key] = prediction
    recovered = None
    if graph is not None:
        context = answer_context(graph) if snapshot_answers else graph.get('sparse_condition')
        if snapshot_answers:
            if not isinstance(context, dict) or any(
                    context.get(k) != observed['input_snapshot'][k] for k in ('dataset', 'snapshot_id')):
                raise ValueError('Graph input snapshot does not match selected gold')
        elif not isinstance(context,dict) or any(k not in context for k in ('dataset','mode','rate','seed')):
            raise ValueError("Graph must declare sparse_condition: {dataset, mode, rate, seed}")
        elif any(any(r[k]!=context[k] for k in ('dataset','mode','rate','seed')) for r in observations):
            raise ValueError("Graph sparsity condition does not match selected gold; select one point")
        if any('snapshot_id' in r and r['snapshot_id'] != context.get('snapshot_id') for r in observations):
            raise ValueError('Graph input snapshot does not match selected gold')
        recovered = graph_pairs(graph)
    rows = [score_question(questions[r['query_id']],r,by_id.get(r['question_id']),ks,recovered) for r in observations]
    groups = defaultdict(list)
    for row in rows:
        if snapshot_answers:
            condition = f"snapshot/{row['snapshot_id']}"
        else:
            rate = f"{row['rate']:g}" if row['rate'] is not None else 'unknown'
            seed = str(row['seed']) if row['seed'] is not None else 'unknown'
            condition = f"condition/{row['mode']}/{rate}/s{seed}"
            if 'snapshot_id' in row:
                condition += f"/snapshot/{row['snapshot_id']}"
        for label in (f"category/{row['category']}",
                      condition,
                      f"zero_answer/{row['zero_answer']}",f"database/{row['db_id']}"):
            groups[label].append(row)
        if 'execution_status' in row:
            groups[f"execution/{row['execution_status']}"].append(row)
            groups[f"potentially_affected/{row['potentially_affected']}"].append(row)
    return {'dataset': manifest['dataset'], 'missing_predictions': len(expected-by_id.keys()),
            'summary': summarize(rows,ks), 'groups': {k:summarize(v,ks) for k,v in sorted(groups.items())},
            'per_question': rows}


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--gold',type=Path,required=True,help='out/sparse_filtered/<dataset> directory')
    ap.add_argument('--predictions',type=Path,required=True)
    ap.add_argument('--graph',type=Path)
    ap.add_argument('--conditions',type=Path,help='Separate portable-NL observation directory or conditions.jsonl')
    ap.add_argument('--mode',choices=['clean','pk_null','fk_null','row_sample','unknown'])
    ap.add_argument('--rate',type=float)
    ap.add_argument('--seed',type=int)
    ap.add_argument('--db-id')
    ap.add_argument('--ks',nargs='+',type=int,default=[5,15])
    ap.add_argument('--out',type=Path,required=True)
    args=ap.parse_args()
    if any(k<1 for k in args.ks):
        ap.error('k must be positive')
    selection = {k:v for k,v in {'mode':args.mode,'rate':args.rate,'seed':args.seed,'db_id':args.db_id}.items() if v is not None}
    result=evaluate(args.gold,jsonl(args.predictions),args.ks,
                    json.loads(args.graph.read_text()) if args.graph else None,selection,conditions=args.conditions)
    args.out.parent.mkdir(parents=True,exist_ok=True)
    args.out.write_text(json.dumps(result,indent=2)+'\n')
    print(json.dumps({k:v for k,v in result.items() if k!='per_question'}))


if __name__=='__main__':
    main()
