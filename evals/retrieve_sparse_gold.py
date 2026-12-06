"""Run the existing JoinGR retrievers on one sparse corpus condition.

Requires the README's retrieval dependencies and sibling JoinGR checkout. The
input graph must be exported from the matching sparse run and include
input_snapshot copied from the observation manifest. Historical experiment-based
condition files remain supported. No gold joins enter the retriever.
"""
import argparse
import hashlib
import importlib.metadata
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from score_sparse_retrieval import evaluate, jsonl
from sparse_gold_common import answer_context


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--gold', type=Path, required=True)
    ap.add_argument('--graph', type=Path, required=True)
    ap.add_argument('--conditions', type=Path, help='Separate portable-NL observation directory or conditions.jsonl')
    ap.add_argument('--encoder', choices=['minilm','bge'], default='minilm')
    ap.add_argument('--method', choices=['vanilla','heuristic','merged'], default='merged')
    ap.add_argument('--out', type=Path, required=True)
    ap.add_argument('--query-cache', type=Path, default=ROOT / 'out/query_cache')
    args = ap.parse_args()
    graph = json.loads(args.graph.read_text())
    context = answer_context(graph)
    selection = {k:context[k] for k in ('snapshot_id','mode','rate','seed') if k in context}
    # Check corpus integrity and graph condition before building embeddings.
    evaluate(args.gold, [], graph=graph, selection=selection, conditions=args.conditions)
    questions = {r['query_id']:r for r in jsonl(args.gold/'questions.jsonl')}
    observation_path = args.conditions or args.gold/'conditions.jsonl'
    if observation_path.is_dir():
        observation_path = observation_path/'conditions.jsonl'
    observations = [r for r in jsonl(observation_path) if all(r.get(k)==v for k,v in selection.items())]

    from sentence_transformers import SentenceTransformer
    from baselines import index as bl_index, run as bl_run
    from baselines.joingr import ENCODERS, load_embeddings, save_graph

    base = context['dataset'].removesuffix('_obfuscated').removesuffix('_stripped')
    digest = hashlib.sha256(args.graph.read_bytes()).hexdigest()[:12]
    if 'snapshot_id' in context:
        setting = f"sparse_gold__{context['dataset']}__snapshot_{context['snapshot_id']}__{digest}"
    else:
        setting = f"sparse_gold__{context['dataset']}__{context['mode']}__{context['rate']}__s{context['seed']}__{digest}"
    save_graph({**graph, 'queries': []}, base, setting)
    model = SentenceTransformer(ENCODERS[args.encoder])
    bl_index.build(base, setting, args.encoder, model=model)
    node_ids, node_emb, index, edge_emb = load_embeddings(base, setting, args.encoder)
    ctx = {'node_ids':node_ids, 'node_emb':node_emb, 'index':index, 'edge_emb':edge_emb,
           'tnm':graph['table_node_map'], 'node_to_edges':graph['node_to_edges'],
           'edge_to_nodes':graph['edge_to_nodes']}
    from sparse_retrieval_cache import GraphScores, QueryEncoder
    identity = {'model': ENCODERS[args.encoder], 'max_seq_length': model.max_seq_length,
                'device': str(model.device), 'dtype': str(model[0].auto_model.dtype),
                'revision': getattr(model[0].auto_model.config, '_commit_hash', None),
                'versions': {name: importlib.metadata.version(name) for name in ('torch', 'transformers', 'sentence-transformers')}}
    if identity['revision'] is None:
        weights = hashlib.sha256()
        for name, parameter in model.named_parameters():
            weights.update(name.encode())
            weights.update(parameter.detach().cpu().float().numpy().tobytes())
        identity['weights_sha256'] = weights.hexdigest()
    model = QueryEncoder(model, args.query_cache, identity)
    predictions = []
    started = time.monotonic()
    with GraphScores(bl_run.search) as cache:
        for number, observation in enumerate(observations, 1):
            question = questions[observation['query_id']]
            cache.begin_query()
            ranked = bl_run.METHODS[args.method](question['question'],model,ctx)
            predictions.append({'question_id':observation['question_id'], 'ranked_tables':ranked,
                                'encoder':args.encoder, 'method':args.method})
            if number % 250 == 0:
                print(f'Retrieved {number}/{len(observations)} questions in {time.monotonic()-started:.1f}s', flush=True)
    result = evaluate(args.gold,predictions,graph=graph,selection=selection,conditions=args.conditions)
    args.out.parent.mkdir(parents=True,exist_ok=True)
    args.out.write_text(''.join(json.dumps(r)+'\n' for r in predictions))
    scores_path = args.out.with_suffix('.scores.json')
    scores_path.write_text(json.dumps(result,indent=2)+'\n')
    print(json.dumps({'predictions':str(args.out),'scores':str(scores_path),'summary':result['summary']}))


if __name__=='__main__':
    main()
