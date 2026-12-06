"""Run the full pipeline and sparse-gold retrieval evaluation in an isolated workspace.

Uses the active Python environment. Requires the sibling JoinGR-E656 source,
retrieval dependencies, and Voyager credentials for the default LLM run.
Successful stages are checkpointed; --resume continues the same configuration.
"""
import argparse
import hashlib
import importlib.metadata
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

from sparse_gold_common import ROOT, read
from score_sparse_retrieval import evaluate

sys.path.insert(0, str(ROOT))


def combine_graphs(directory, databases, condition):
    combined = {k: {} for k in ('nodes', 'edges', 'edge_to_nodes', 'node_to_edges')}
    combined['table_node_map'] = {'by_table': {}, 'by_node': {}}
    for db in databases:
        graph = read(Path(directory) / f'{db}.json')
        for key in ('nodes', 'edges', 'edge_to_nodes', 'node_to_edges'):
            overlap = combined[key].keys() & graph[key].keys()
            if overlap:
                raise ValueError(f'Duplicate {key} identifiers while combining {db}')
            combined[key].update(graph[key])
        for key in ('by_table', 'by_node'):
            overlap = combined['table_node_map'][key].keys() & graph['table_node_map'][key].keys()
            if overlap:
                raise ValueError(f'Duplicate {key} identifiers while combining {db}')
            combined['table_node_map'][key].update(graph['table_node_map'][key])
    combined['sparse_condition'] = condition
    return combined


def default_work_directory(dataset, tag, portable):
    root = ROOT / 'out/sparse_runs'
    return (root / 'nl' if portable else root) / dataset / tag


def reuse_sparse_inputs(directory, destination, manifest, context):
    """Reuse data read-only only when its original mask/source contract matches."""
    directory = directory.resolve()
    existing = read(directory / 'condition.json')
    if existing['sparse_condition'] != context:
        raise ValueError('Existing sparse inputs belong to a different condition')
    provenance = read(Path(existing.get('provenance_manifest') or existing['gold_manifest']))
    def contract(value):
        return {d['db_id']: {k: d[k] for k in ('schema', 'source', 'source_bytes', 'source_columns', 'target_columns')}
                for d in value['databases']}
    if contract(provenance) != contract(manifest):
        raise ValueError('Existing sparse inputs use different source data or perturbation columns')
    for filename in existing['files']:
        if not (directory / filename).is_file():
            raise FileNotFoundError(directory / filename)
    if destination.exists() or destination.is_symlink():
        raise FileExistsError(destination)
    destination.symlink_to(directory, target_is_directory=True)


def reusable_profiles(directory, workspace, dataset, seed, dbs):
    """Accept an unchanged Stage 1 cache only for the exact reused inputs."""
    previous = directory.parent
    state_path = previous / 'run.json'
    environment_path = previous / 'environment.json'
    if not state_path.exists() or not environment_path.exists():
        return None
    state = read(state_path)
    if state['stages'].get('02_profile', {}).get('status') != 'complete':
        return None
    expected = ['src/profile_columns.py', '--dataset', dataset, '--force', '--seed', str(seed)]
    if state['stages']['02_profile'].get('command', [])[1:] != expected:
        return None
    if read(environment_path).get('duckdb') != importlib.metadata.version('duckdb'):
        return None
    for relative in ('src/profile_columns.py', 'src/duckdb_driver.py'):
        old = previous / 'workspace' / relative
        if not old.exists() or old.read_bytes() != (workspace / relative).read_bytes():
            return None
    files = []
    for db in dbs:
        path = previous / 'workspace/out/profiles' / dataset / f'{db["db_id"]}.json'
        if not path.is_file():
            return None
        profile = read(path)
        if (profile.get('dataset'), profile.get('db_id'), profile.get('seed'), profile.get('duckdb_schema')) != (
                dataset, db['db_id'], seed, db['duckdb_schema']):
            return None
        if set(profile['tables']) != set(db['tables']):
            return None
        data = directory / db['duckdb_file']
        if max(data.stat().st_mtime_ns, data.stat().st_ctime_ns) > path.stat().st_mtime_ns:
            return None
        files.append(path)
    return files


def run(args):
    gold = (args.gold or ROOT / 'out/sparse_filtered' / args.dataset).resolve()
    context = {'dataset': args.dataset, 'mode': args.mode, 'rate': args.rate, 'seed': args.seed}
    manifest = read(gold / 'manifest.json')
    if manifest['dataset'] != args.dataset:
        raise ValueError('Dataset does not match the gold corpus')
    # Validate the gold hashes and condition before running any expensive stages.
    portable = manifest.get('format') == 'portable_sparse_nl_v1'
    if portable:
        from portable_sparse_gold import load_questions
        load_questions(gold)
    else:
        evaluate(gold, [], selection=context)
    tag = f'{args.mode}_{args.rate:g}_s{args.seed}'
    work = (args.work_dir or default_work_directory(args.dataset, tag, portable)).resolve()
    workspace = work / 'workspace'
    config = {**context, 'gold': str(gold), 'encoder': args.encoder, 'method': args.method,
              'llm': not args.no_llm, 'reasoning_effort': args.reasoning_effort, 'workers': args.workers,
              'batch_columns': args.batch_columns, 'batch_candidates': args.batch_candidates}
    input_dir = getattr(args, 'input_dir', None)
    if input_dir:
        input_dir = input_dir.resolve()
        config['input_dir'] = str(input_dir)
    state_path = work / 'run.json'
    if state_path.exists():
        if not args.resume:
            raise FileExistsError(f'{work} already has a run; use --resume or a new --work-dir')
        state = read(state_path)
        previous = {**{'batch_columns': 0, 'batch_candidates': 0}, **state['config']}
        changed = {k for k in config if previous.get(k) != config[k]}
        if changed:
            adjustable = {'batch_columns', 'batch_candidates'}
            if changed - adjustable or state['stages'].get('05_describe', {}).get('status') == 'complete':
                raise ValueError('Resume configuration differs from completed stages; use another work directory')
            state.setdefault('config_history', []).append(state['config'])
        state['config'] = config
    else:
        if work.exists() and any(work.iterdir()):
            raise FileExistsError(f'{work} is not empty; choose a new directory')
        work.mkdir(parents=True, exist_ok=True)
        workspace.mkdir()
        for name in ('src', 'poc', 'baselines', 'evals'):
            shutil.copytree(ROOT / name, workspace / name, ignore=shutil.ignore_patterns('__pycache__'))
        # Pipeline modules derive output paths from their own location.
        filtered = workspace / 'out/filtered' / args.dataset
        filtered.mkdir(parents=True)
        ids = {d['db_id'] for d in manifest['databases']}
        dbs = [d for d in read(ROOT / 'out/filtered' / args.dataset / 'databases.json') if d['db_id'] in ids]
        if {d['db_id'] for d in dbs} != ids:
            raise ValueError('Gold database list does not match the pipeline worklist')
        (filtered / 'databases.json').write_text(json.dumps(dbs, indent=2) + '\n')
        upstream = ROOT.parent / 'JoinGR-E656'
        if not (upstream / 'joingraph/search_heuristic.py').is_file():
            raise FileNotFoundError(f'Missing JoinGR source at {upstream}')
        (work / 'JoinGR-E656').symlink_to(upstream, target_is_directory=True)
        if (ROOT / '.env').exists():
            (workspace / '.env').symlink_to(ROOT / '.env')
        cache = ROOT / 'out/llm_cache'
        cache.mkdir(parents=True, exist_ok=True)
        (workspace / 'out/llm_cache').symlink_to(cache, target_is_directory=True)
        query_cache = ROOT / 'out/query_cache'
        query_cache.mkdir(parents=True, exist_ok=True)
        (workspace / 'out/query_cache').symlink_to(query_cache, target_is_directory=True)
        state = {'config': config, 'stages': {}, 'status': 'running'}
    (work / 'logs').mkdir(exist_ok=True)

    def save():
        state_path.write_text(json.dumps(state, indent=2) + '\n')

    versions = {'python': sys.version, 'executable': sys.executable}
    for name in ('duckdb', 'sentence-transformers', 'faiss-cpu', 'torch', 'transformers', 'numpy', 'sqlglot'):
        try:
            versions[name] = importlib.metadata.version(name)
        except importlib.metadata.PackageNotFoundError:
            versions[name] = None
    (work / 'environment.json').write_text(json.dumps(versions, indent=2) + '\n')
    env = {**os.environ, 'DECODE_JOIN_DUCKDB_DIR': str(work / 'databases'),
           'TOKENIZERS_PARALLELISM': 'false', 'PYTHONUNBUFFERED': '1', 'OMP_NUM_THREADS': '4'}
    save()

    def stage(name, arguments=None, action=None):
        if state['stages'].get(name, {}).get('status') == 'complete':
            print(f'{name}: already complete', flush=True)
            return
        started = time.time()
        entry = {'status': 'running', 'started_utc': time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())}
        state['stages'][name] = entry
        state['status'] = 'running'
        save()
        print(f'{name}: starting (log: {work / "logs" / (name + ".log")})', flush=True)
        try:
            if action is not None:
                action()
            else:
                command = [sys.executable, *arguments]
                entry['command'] = command
                save()
                with (work / 'logs' / f'{name}.log').open('a') as log:
                    log.write('\n' + json.dumps({'stage': name, 'started_utc': entry['started_utc'], 'command': command}) + '\n')
                    log.flush()
                    subprocess.run(command, cwd=workspace, env=env, stdout=log, stderr=subprocess.STDOUT, check=True)
        except Exception as error:
            entry.update(status='failed', error=str(error), seconds=round(time.time() - started, 2))
            state['status'] = 'failed'
            save()
            raise
        entry.update(status='complete', seconds=round(time.time() - started, 2))
        save()
        print(f'{name}: complete in {entry["seconds"]}s', flush=True)

    dataset = ['--dataset', args.dataset]
    run_name = 'sparse'
    if input_dir:
        stage('01_materialize', action=lambda: reuse_sparse_inputs(input_dir, work / 'databases', manifest, context))
    else:
        stage('01_materialize', ['evals/materialize_sparse_gold.py', '--gold', str(gold), '--out', str(work / 'databases'),
                                 '--mode', args.mode, '--rate', str(args.rate), '--seed', str(args.seed)])
    if portable:
        stage('01b_observe_gold', ['evals/observe_sparse_nl_gold.py', '--gold', str(gold),
                                  '--db-dir', str(work / 'databases'), '--out', str(work / 'gold_condition')])
    dbs = read(workspace / 'out/filtered' / args.dataset / 'databases.json')
    cached = reusable_profiles(input_dir, workspace, args.dataset, args.seed, dbs) if input_dir else None
    if cached:
        def copy_profiles():
            target = workspace / 'out/profiles' / args.dataset
            target.mkdir(parents=True, exist_ok=True)
            for path in cached:
                shutil.copy2(path, target / path.name)
            provenance = {'source': str(input_dir), 'seed': args.seed,
                          'validation': 'matching profiler/driver code, DuckDB version, schema, seed and unchanged input timestamps',
                          'profiles': {str(path): hashlib.sha256(path.read_bytes()).hexdigest() for path in cached}}
            (work / 'profile_cache.json').write_text(json.dumps(provenance, indent=2) + '\n')
            print('Reused verified Stage 1 profiles; Stages 2a/2b will rerun', flush=True)
        stage('02_profile', action=copy_profiles)
    else:
        stage('02_profile', ['src/profile_columns.py', *dataset, '--force', '--seed', str(args.seed)])
    stage('02b_overlaps', ['src/profile_columns.py', *dataset, '--overlaps'])   # Stage 2b's repair_isolated (hybrid preset)
    stage('03_primary_keys', ['src/primary_keys.py', *dataset, '--run', run_name,
                             *(['--no-names'] if args.dataset.endswith('_obfuscated') else [])])
    stage('04_foreign_keys', ['src/foreign_keys.py', *dataset, '--keys-run', run_name, '--run', run_name])
    dbs = read(workspace / 'out/filtered' / args.dataset / 'databases.json')
    graph_dir = workspace / 'out/joingr' / args.dataset / run_name
    if not args.no_llm:
        stage('05_describe', ['src/describe_columns.py', *dataset, '--joins-run', run_name, '--run', run_name,
                              '--reasoning-effort', args.reasoning_effort, '--workers', str(args.workers),
                              '--batch-columns', str(args.batch_columns), '--batch-candidates', str(args.batch_candidates)])
        stage('06_export', ['src/export_joingr.py', *dataset, '--stage3-run', run_name, '--run', run_name,
                            '--reasoning-effort', args.reasoning_effort, '--workers', str(args.workers),
                            '--batch-columns', str(args.batch_columns)])
    else:
        def stats_export():
            from poc.export import build
            graph_dir.mkdir(parents=True, exist_ok=True)
            for db in dbs:
                db_id = db['db_id']
                outputs = {'profiles': read(workspace / 'out/profiles' / args.dataset / f'{db_id}.json'),
                           'keys': read(workspace / 'out/keys' / args.dataset / run_name / f'{db_id}.json'),
                           'joins': read(workspace / 'out/joins' / args.dataset / run_name / f'{db_id}.json')}
                graph = build({db_id: outputs}, 'stats', {'export': {'table_key': '{db}.{table}'}})
                (graph_dir / f'{db_id}.json').write_text(json.dumps(graph) + '\n')
        stage('06_export_stats', action=stats_export)

    graph_path = work / 'graph.json'

    def assemble():
        actual = read(work / 'databases/condition.json')['sparse_condition']
        if actual != context:
            raise ValueError('Materialized data condition differs from run configuration')
        graph = combine_graphs(graph_dir, [d['db_id'] for d in dbs], actual)
        if portable:
            answers = read(work / 'gold_condition/manifest.json')
            if 'input_snapshot' in answers:
                graph['input_snapshot'] = answers['input_snapshot']
        graph['pipeline_config'] = config
        graph_path.write_text(json.dumps(graph) + '\n')

    stage('07_combine', action=assemble)
    predictions = work / 'results' / f'{args.encoder}_{args.method}.jsonl'
    stage('08_retrieve_score', ['evals/retrieve_sparse_gold.py', '--gold', str(gold), '--graph', str(graph_path),
                                *(['--conditions', str(work / 'gold_condition')] if portable else []),
                                '--encoder', args.encoder, '--method', args.method, '--out', str(predictions)])
    state.update(status='complete', predictions=str(predictions), scores=str(predictions.with_suffix('.scores.json')))
    save()
    print(json.dumps({'scores': state['scores'], 'summary': read(state['scores'])['summary']}), flush=True)
    return state


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--dataset', required=True)
    ap.add_argument('--gold', type=Path)
    ap.add_argument('--mode', required=True, choices=['clean', 'pk_null', 'fk_null', 'row_sample'])
    ap.add_argument('--rate', type=float, required=True)
    ap.add_argument('--seed', type=int, default=0)
    ap.add_argument('--encoder', choices=['minilm', 'bge'], default='minilm')
    ap.add_argument('--method', choices=['vanilla', 'heuristic', 'merged'], default='merged')
    ap.add_argument('--workers', type=int, default=4)
    ap.add_argument('--batch-columns', type=int, default=0, help='column budget per describe/refine request; 0: one table per request')
    ap.add_argument('--batch-candidates', type=int, default=0, help='candidate budget per adjudication request; 0: one source group per request')
    ap.add_argument('--reasoning-effort', choices=['none', 'low', 'medium', 'high'], default='low')
    ap.add_argument('--work-dir', type=Path)
    ap.add_argument('--input-dir', type=Path, help='Reuse verified sparse databases and compatible Stage 1 profiles; rerun inference and evaluation')
    ap.add_argument('--resume', action='store_true')
    ap.add_argument('--no-llm', action='store_true', help='statistics-only baseline; skips descriptions and refinement')
    args = ap.parse_args()
    if args.workers < 1 or args.batch_columns < 0 or args.batch_candidates < 0:
        ap.error('--workers must be positive and batch budgets nonnegative')
    run(args)


if __name__ == '__main__':
    main()
