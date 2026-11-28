"""Create conditions.jsonl by executing frozen gold SQL on one actual sparse copy.

Requires frozen NL/SQL gold and compatible database files. Answers are identified
by database fingerprints, independently of sparsification settings. Reads inputs
read-only, never edits questions.jsonl, and retains empty results and execution
failures. No LLM or JoinGR is required.
"""
import argparse
import json
from collections import Counter
from contextlib import ExitStack
from pathlib import Path

import duckdb

from sparse_gold_common import ANSWERS_FORMAT, ROOT, read, stable_id
from portable_sparse_gold import (affected, execute_reference, jsonl, load_questions,
                                  schema_columns, sha256, write_json, write_jsonl)


def dataset_name(db_dir, name=None):
    """Use the supplied copy's directory name, including conventional run layouts."""
    directory = Path(db_dir)
    if name is None:
        name = directory.name
        if name == 'databases':
            name = directory.parent.name
            dataset = directory.parent.parent.name
            if dataset.endswith(('_stripped', '_obfuscated')):
                name = f'{dataset}__{name}'
    if not name or not name.strip() or name in ('.', '..') or any(c in name for c in '/\\'):
        raise ValueError('Dataset name must be a nonempty directory name without path separators')
    return name


def input_paths(gold, db_dir):
    manifest, questions = load_questions(gold)
    worklist = {d['db_id']: d for d in read(ROOT / 'out/filtered' / manifest['dataset'] / 'databases.json')}
    paths = {db: (db_dir / worklist[db]['duckdb_file']).resolve()
             for db in {q['db_id'] for q in questions}}
    for path in paths.values():
        if not path.is_file():
            raise FileNotFoundError(f'Sparse input does not exist: {path}')
    return manifest, questions, worklist, paths


def observe(gold, db_dir, out=None, reference=None, timeout=5, max_rows=100000, mask=None, name=None):
    name = dataset_name(db_dir, name)
    out = out or gold / 'conditions' / name
    if out.exists() and any(out.iterdir()):
        raise FileExistsError(f'{out} already contains observations; choose another --out')
    manifest, questions, worklist, database_paths = input_paths(gold, db_dir)
    metadata_path = db_dir / 'condition.json'
    metadata = read(metadata_path) if metadata_path.exists() else {}
    actual = metadata.get('sparse_condition', {})
    if actual.get('dataset') is not None and actual['dataset'] != manifest['dataset']:
        raise ValueError('Dataset differs from the actual input condition.json')
    # Optional generator provenance affects impact annotations only. It never
    # selects questions, identifies answers, or changes the executed SQL.
    perturbation = {key: actual[key] for key in ('mode', 'rate', 'seed')
                    if actual.get(key) is not None and actual[key] != 'unknown'}
    context = {'dataset': manifest['dataset']}
    before_stats = {p: (p.stat().st_size, p.stat().st_mtime_ns) for p in set(database_paths.values())}
    fingerprints = {str(p): sha256(p) for p in sorted(set(database_paths.values()))}
    # Use content and logical DB identity, so moving identical files does not
    # change their ID and generator metadata never enters answer identity.
    context['snapshot_id'] = stable_id([
        [db, worklist[db]['duckdb_file'], worklist[db]['duckdb_schema'], fingerprints[str(path)]]
        for db, path in sorted(database_paths.items())])
    tag = f'snapshot_{context["snapshot_id"]}'
    clean = {}
    if reference:
        ref_manifest = read(reference / 'manifest.json')
        if (ref_manifest['questions.jsonl_sha256'] != manifest['questions.jsonl_sha256']
                or ref_manifest['dataset'] != manifest['dataset']):
            raise ValueError('Reference observations use a different frozen corpus or variant')
        if sha256(reference / 'conditions.jsonl') != ref_manifest['conditions.jsonl_sha256']:
            raise ValueError('Reference conditions.jsonl differs from its manifest')
        clean = {r['query_id']: r for r in jsonl(reference / 'conditions.jsonl')}

    # Known harness masks come from the manifest that actually materialized this copy.
    provenance = metadata.get('provenance_manifest') or metadata.get('gold_manifest')
    audit = {}
    if provenance and Path(provenance).is_file():
        audit = {d['db_id']: d for d in read(provenance)['databases']}
    explicit_mask = read(mask) if mask else None
    stats = Counter()
    observations = []
    with ExitStack() as stack:
        connections = {p: stack.enter_context(duckdb.connect(str(p), read_only=True))
                       for p in set(database_paths.values())}
        for con in connections.values():
            con.execute('SET threads=2')
        schemas = {db: schema_columns(connections[p], worklist[db]['duckdb_schema'])
                   for db, p in database_paths.items()}
        # Reject a different schema before producing any observations.
        for question in questions:
            schema = schemas[question['db_id']]
            if any(table.split('.', 1)[1].lower() not in schema for table in question['gold_tables']):
                raise ValueError(f'Incompatible sparse schema for {question["query_id"]}')
            if any(t.lower() not in schema or c.lower() not in schema[t.lower()]
                   for t, c in question['column_references']):
                raise ValueError(f'Incompatible sparse columns for {question["query_id"]}')

        for index, question in enumerate(questions):
            db = question['db_id']
            result = execute_reference(connections[database_paths[db]], question['gold_sql'], timeout, max_rows)
            stats[result['status']] += 1
            db_audit = audit.get(db)
            sources = db_audit['source_columns'] if db_audit else []
            targets = db_audit['target_columns'] if db_audit else []
            if manifest['dataset'].endswith('_obfuscated'):
                original = manifest['schema'][db]
                def shown(rows):
                    return [(t, f"col_{original[t.lower()][c.lower()]['position']:03d}") for t,c in rows]
                sources, targets = shown(sources), shown(targets)
            impact = affected(question, perturbation.get('mode'), sources, targets,
                              tables=question['gold_tables'], known=db_audit is not None,
                              rate=perturbation.get('rate'))
            if explicit_mask is not None:
                columns = [row[1:] for row in explicit_mask.get('columns', []) if row[0] == db]
                table_names = [f'{row[0]}.{row[1]}' for row in explicit_mask.get('tables', []) if row[0] == db]
                column_impact = affected(question, 'fk_null', source_columns=columns)
                table_impact = affected(question, 'row_sample', tables=table_names)
                impact = {'potentially_affected': column_impact['potentially_affected'] or table_impact['potentially_affected'],
                          'columns': column_impact['columns'], 'tables': table_impact['tables'], 'reason': 'explicit perturbation manifest'}
            prior = clean.get(question['query_id'], {}).get('expected_result', {})
            changed = None
            if prior.get('status') == 'ok' and result['status'] == 'ok':
                changed = (prior['row_count'], prior['multiset_sha256']) != (result['row_count'], result['multiset_sha256'])
            observation = {**context, 'query_id': question['query_id'], 'db_id': db,
                           'question_id': f'{question["query_id"]}:{manifest["dataset"]}:{tag}',
                           'expected_result': result, 'execution_status': result['status'],
                           'zero_answer': result.get('empty_result'), 'impact': impact,
                           'result_changed_from_reference': changed}
            observations.append(observation)
            if (index + 1) % 250 == 0:
                print(f'{tag}: {index+1}/{len(questions)} observed; {dict(stats)}', flush=True)
    if sha256(gold / 'questions.jsonl') != manifest['questions.jsonl_sha256']:
        raise ValueError('Frozen questions changed during observation')
    if any((p.stat().st_size, p.stat().st_mtime_ns) != before for p,before in before_stats.items()):
        raise ValueError('Input databases changed during observation')
    out.mkdir(parents=True, exist_ok=True)
    write_jsonl(out / 'conditions.jsonl', observations)
    report = {'format': ANSWERS_FORMAT, 'dataset': manifest['dataset'], 'sparse_dataset': name,
              'input_directory': str(db_dir.resolve()), 'input_snapshot': context,
              'questions': len(questions), 'questions.jsonl_sha256': manifest['questions.jsonl_sha256'],
              'conditions.jsonl_sha256': sha256(out / 'conditions.jsonl'),
              'gold': str(gold.resolve()), 'database_sha256': fingerprints,
              'input_provenance': {key: metadata[key] for key in ('provenance_manifest', 'gold_manifest') if key in metadata},
              'timeout_seconds': timeout, 'max_rows': max_rows,
              'execution_status_counts': dict(stats),
              'empty_results': sum(r['zero_answer'] is True for r in observations),
              'potentially_affected': sum(r['impact']['potentially_affected'] is True for r in observations),
              'affected_unknown': sum(r['impact']['potentially_affected'] is None for r in observations),
              'reference': str(reference.resolve()) if reference else None,
              'reference_conditions_sha256': sha256(reference / 'conditions.jsonl') if reference else None,
              'changed_from_reference': sum(r['result_changed_from_reference'] is True for r in observations),
              'duckdb_version': duckdb.__version__,
              'notes': ['Every frozen question is retained, including execution failures and empty results.',
                        'Answer identity uses the frozen gold and input database snapshot; generator settings are not required.',
                        'zero_answer means an empty result set; a scalar COUNT(*)=0 is recorded separately.',
                        'Potential impact follows SQL column lineage; it does not assert a changed answer.',
                        'Exact multiset fingerprints preserve duplicates; floating tolerance and tie ordering are not adjudicated.']}
    if perturbation:
        report['perturbation'] = perturbation
    write_json(out / 'manifest.json', report)
    print(json.dumps({'out': str(out), 'questions': len(questions), 'execution': dict(stats),
                      'empty_results': report['empty_results'], 'changed_from_reference': report['changed_from_reference']}), flush=True)
    return report


def observe_batch(plan, timeout=5, max_rows=100000, resume=False):
    """Execute a list of named sparse inputs, sharing their fixed gold corpora."""
    jobs = read(plan)['jobs']
    if not jobs:
        raise ValueError('Batch plan contains no jobs')
    prepared, destinations = [], set()
    for job in jobs:
        gold, db_dir = Path(job['gold']).resolve(), Path(job['db_dir']).resolve()
        name = dataset_name(db_dir, job.get('name'))
        out = Path(job['out']).resolve() if job.get('out') else gold / 'conditions' / name
        if out in destinations:
            raise ValueError(f'Duplicate batch output: {out}')
        destinations.add(out)
        # Discover all missing inputs before starting expensive SQL execution.
        input_paths(gold, db_dir)
        prepared.append((gold, db_dir, name, out))
    result = {'status': 'running', 'plan': str(plan.resolve()), 'jobs': []}
    report_path = plan.with_suffix('.results.json')
    for gold, db_dir, name, out in prepared:
        print(f'Observing {name} using {gold.name}', flush=True)
        if resume and (out / 'manifest.json').is_file():
            info = read(out / 'manifest.json')
            manifest, questions, _, paths = input_paths(gold, db_dir)
            fingerprints = {str(p): sha256(p) for p in sorted(set(paths.values()))}
            if (info.get('format') != ANSWERS_FORMAT or info.get('sparse_dataset') != name
                    or info['questions.jsonl_sha256'] != manifest['questions.jsonl_sha256']
                    or info['conditions.jsonl_sha256'] != sha256(out / 'conditions.jsonl')
                    or info['database_sha256'] != fingerprints
                    or info['timeout_seconds'] != timeout or info['max_rows'] != max_rows):
                raise ValueError(f'Cannot resume changed inputs, settings or answers: {out}')
            rows = jsonl(out / 'conditions.jsonl')
            if len(rows) != len(questions) or {r['query_id'] for r in rows} != {q['query_id'] for q in questions}:
                raise ValueError(f'Existing answers do not cover the frozen gold: {out}')
        else:
            info = observe(gold, db_dir, out=out, timeout=timeout, max_rows=max_rows, name=name)
        result['jobs'].append({'dataset': info['dataset'], 'sparse_dataset': name, 'gold': str(gold),
                               'conditions': str(out), 'input_snapshot': info['input_snapshot'],
                               'questions': info['questions'], 'execution_status_counts': info['execution_status_counts']})
        temporary = report_path.with_suffix('.tmp')
        write_json(temporary, result)
        temporary.replace(report_path)
    result['status'] = 'complete'
    write_json(report_path, result)
    return result


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--gold', type=Path)
    ap.add_argument('--db-dir', type=Path)
    ap.add_argument('--name', help='Sparse dataset name; defaults to the input directory name')
    ap.add_argument('--out', type=Path)
    ap.add_argument('--batch', type=Path, help='JSON plan with jobs containing gold, db_dir, and optional name/out paths')
    ap.add_argument('--resume', action='store_true', help='Verify and reuse completed jobs in a batch')
    ap.add_argument('--reference', type=Path, help='clean observation directory for result-change comparisons')
    ap.add_argument('--mask', type=Path, help='JSON: columns [[db,table,shown_column]], tables [[db,table]]')
    ap.add_argument('--timeout', type=float, default=5)
    ap.add_argument('--max-rows', type=int, default=100000)
    args = ap.parse_args()
    if args.timeout <= 0 or args.max_rows < 1:
        ap.error('timeout and max-rows must be positive')
    if args.batch:
        if any((args.gold, args.db_dir, args.name, args.out, args.reference, args.mask)):
            ap.error('--batch cannot be combined with single-dataset arguments')
        observe_batch(args.batch.resolve(), args.timeout, args.max_rows, args.resume)
        return
    if not args.gold or not args.db_dir:
        ap.error('Provide --gold and --db-dir, or --batch')
    if args.resume:
        ap.error('--resume is available with --batch')
    observe(args.gold.resolve(), args.db_dir.resolve(), out=args.out, reference=args.reference,
            timeout=args.timeout, max_rows=args.max_rows, mask=args.mask, name=args.name)


if __name__ == '__main__':
    main()
