"""Retrieval on a sparse copy, scored with the original filtered gold and with the new sparse gold.

The same graphs (JoinGR alone, and DECODE-JOIN Stages 1-4 run on each sparse copy) are scored
on several question sets, through the unchanged JoinGR harness (baselines.run.evaluate):

  original           the filtered multi-table gold (export_gold.py), original text and labels
  original_kept      the same, only the items the new gold keeps (unchanged, new answer, reworded)
  original_dropped   the items the new gold drops (empty / NULL / zero answers, dropped columns, ...)
  new                the new gold's benchmark.jsonl: reworded text where it was rewritten
  rewritten_before   reworded items only, original text      } paired: the effect of the rewording;
  rewritten_after    reworded items only, reworded text      } empty unless made with --include-rewritten
  sparsity           the sparsity-targeted questions (sparsity_questions.jsonl)

Gold tables and columns: the harness's labels for an original question (gold/<benchmark>.json);
a reworded question adds every column its new SQL reads (IS NOT NULL guards); a sparsity question
uses the columns and tables its SQL reads. All are graph node ids, so every graph is scored alike.

    python evals/score_sparse_gold.py --dataset bird_stripped --gold-run out/sparse_gold/bird/pk_null_0.1 \
        --pipeline s0=out/sparse_eval/bird_stripped/pk_null_0.1_s0/quartile/out/joingr/bird_stripped/ddb_full ...
"""
import argparse
import json
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / 'src'), str(ROOT / 'evals')]
from baselines import index as bl_index, run as bl_run                     # noqa: E402
from baselines.gold_columns import schema_index                             # noqa: E402
from baselines.joingr import embeddings_dir, load_graph, save_graph        # noqa: E402
from poc.evaluate.retrieval import to_scoring_space                        # noqa: E402
import duckdb                                                               # noqa: E402
import labels                                                               # noqa: E402
from rebucket_sparse_gold import read_jsonl                                 # noqa: E402
from score_joingr import Names                                              # noqa: E402
from sql_results import lineage, prepare, schema_columns                    # noqa: E402

METHODS = ('vanilla', 'heuristic', 'merged')


class Labels:
    """Gold tables and column node ids for questions, keyed by our gold ids."""

    def __init__(self, base, manifest):
        self.baseline = load_graph(base, 'documented')
        self.columns_by_db, self.table_keys = schema_index(self.baseline)
        self.official = {str(x['i']): set(x['gold_columns']) for x in json.loads((ROOT / f'gold/{base}.json').read_text())}
        self.harness = {str(q['question_id']): q for q in self.baseline['queries']}
        databases = json.loads(Path(manifest['databases']).read_text())
        self.schemas = {d['db_id'].lower(): d['duckdb_schema'] for d in databases}
        ref = (manifest.get('reference') or manifest['original'])['path']
        with duckdb.connect(ref, read_only=True) as con:
            self.tables = {db: schema_columns(con, s) for db, s in self.schemas.items()}

    def from_sql(self, sql, db):
        tree = prepare(sql, 'duckdb', self.schemas[db], self.tables[db])
        columns, tables, _ = lineage(tree)
        index = {k.lower(): v for k, v in self.columns_by_db.get(db, {}).items()}
        cols = {index[t][c] for t, c in columns if t in index and c in index[t]}
        keys = {self.table_keys[(db, t)] for t in tables if (db, t) in self.table_keys}
        return cols, keys

    def original(self, qid):
        q = self.harness[str(qid)]
        return q['question'], set(q['gold_tables']), self.official.get(str(qid), set())


def question(key, text, tables, columns, store):
    store[key] = columns
    return {'question': text, 'gold_tables': sorted(tables), 'gold_index': key}


def question_sets(base, gold_path, gold_run):
    manifest = json.loads((gold_run / 'manifest.json').read_text())
    lab = Labels(base, manifest)
    gold_ids = [str(r['id']) for r in read_jsonl(gold_path)]
    bench = read_jsonl(gold_run / 'benchmark.jsonl')
    store, sets = {}, {k: [] for k in ('original', 'original_kept', 'original_dropped', 'new',
                                       'rewritten_before', 'rewritten_after', 'sparsity')}
    kept_ids = set()
    for b in bench:
        oid = str(b.get('provenance', {}).get('original_query_id', b['query_id']))
        kept_ids.add(oid)
        text, tables, cols = lab.original(oid)
        if b['subset'] == 'rewritten':
            extra_cols, extra_tables = lab.from_sql(b['gold_sql'], b['db_id'])
            sets['new'].append(question(f'n:{b["query_id"]}', b['question'], tables | extra_tables, cols | extra_cols, store))
            sets['rewritten_before'].append(question(f'o:{oid}', text, tables, cols, store))
            sets['rewritten_after'].append(question(f'n:{b["query_id"]}', b['question'], tables | extra_tables,
                                                    cols | extra_cols, store))
        else:
            sets['new'].append(question(f'o:{oid}', text, tables, cols, store))
    for oid in gold_ids:
        if oid not in lab.harness:
            continue
        text, tables, cols = lab.original(oid)
        q = question(f'o:{oid}', text, tables, cols, store)
        sets['original'].append(q)
        sets['original_kept' if oid in kept_ids else 'original_dropped'].append(q)
    path = gold_run / 'sparsity_questions.jsonl'
    for s in (read_jsonl(path) if path.exists() else []):
        cols, tables = lab.from_sql(s['gold_sql'], s['db_id'])
        sets['sparsity'].append(question(f's:{s["query_id"]}', s['question'], tables, cols, store))
    return sets, store, lab.baseline


def pipeline_graph(dataset, base, baseline, run_dir):
    g = {'nodes': {}, 'edges': {}, 'edge_to_nodes': {}, 'node_to_edges': {},
         'table_node_map': {'by_table': {}, 'by_node': {}}}
    for f in sorted(Path(run_dir).glob('*.json')):
        if f.name.endswith('.refined.json') or (base == 'beaver' and f.stem != 'dw'):
            continue
        x = json.loads(f.read_text())
        for k in ('nodes', 'edges', 'edge_to_nodes', 'node_to_edges'):
            g[k].update(x[k])
        for k in ('by_table', 'by_node'):
            g['table_node_map'][k].update(x['table_node_map'][k])
    scored, unmatched = to_scoring_space(g, baseline, Names(dataset), [])
    return scored, unmatched


def score(base, graph_name, graph, sets, store, encoder):
    """{set: {method: metrics}} for one graph; node embeddings are built once and shared."""
    source = f'sg__{graph_name}'
    save_graph({**graph, 'queries': []}, base, source)
    if not embeddings_dir(base, source, encoder).exists():
        bl_index.build(base, source, encoder)
    bl_run.load_gold_columns = lambda dataset: store
    out = {}
    for name, qs in sets.items():
        if not qs:
            continue
        setting = f'{source}__{name}'
        save_graph({**graph, 'queries': qs}, base, setting)
        shutil.copytree(embeddings_dir(base, source, encoder), embeddings_dir(base, setting, encoder), dirs_exist_ok=True)
        out[name] = {'n': len(qs)}
        for method in METHODS:
            res, _ = bl_run.evaluate(base, setting, encoder, method)
            s, c = res['summary_fixed'], res.get('summary_columns') or {}
            out[name][method] = {'R@5': s[5]['R'], 'R@15': s[15]['R'], 'PR@15': s[15]['PR'],
                                 'colR@15': c.get(15, {}).get('R'), 'colPR@15': c.get(15, {}).get('PR'),
                                 'n_column_queries': res['n_column_queries']}
        print(json.dumps({'graph': graph_name, 'set': name, **out[name]}), flush=True)
    return out


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--dataset', required=True, help='variant the copies come from, e.g. bird_stripped')
    ap.add_argument('--gold-run', type=Path, required=True, help='rebucket output folder (benchmark.jsonl, ...)')
    ap.add_argument('--gold', type=Path, help='original filtered gold JSONL (default: <gold-run>/../gold.jsonl)')
    ap.add_argument('--pipeline', nargs='*', default=[], help='name=out/joingr/<dataset>/<run> folder of a copy')
    ap.add_argument('--joingr', nargs='*', default=['stripped'], help='JoinGR-alone settings to score as well')
    ap.add_argument('--encoder', default='minilm')
    ap.add_argument('--out', type=Path, help='default <gold-run>/retrieval_comparison.json')
    args = ap.parse_args()
    base = labels.documented(args.dataset)
    sets, store, baseline = question_sets(base, args.gold or args.gold_run.parent / 'gold.jsonl', args.gold_run)
    print(json.dumps({k: len(v) for k, v in sets.items()}), flush=True)
    results = {}
    for setting in args.joingr:
        results[f'joingr_{setting}'] = score(base, f'joingr_{setting}', load_graph(base, setting), sets, store,
                                             args.encoder)
    for item in args.pipeline:
        name, run_dir = item.split('=', 1)
        graph, unmatched = pipeline_graph(args.dataset, base, baseline, run_dir)
        results[f'pipeline_{name}'] = {'unmatched_nodes': unmatched,
                                       'join_edges': sum(e['edge_type'] == 'join' for e in graph['edges'].values()),
                                       **score(base, f'{args.dataset}_{name}', graph, sets, store, args.encoder)}
    out = args.out or args.gold_run / 'retrieval_comparison.json'
    out.write_text(json.dumps({'dataset': args.dataset, 'encoder': args.encoder,
                               'sets': {k: len(v) for k, v in sets.items()}, 'results': results}, indent=1))
    print(f'wrote {out}')


if __name__ == '__main__':
    main()
