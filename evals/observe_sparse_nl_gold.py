"""Create conditions.jsonl by executing frozen gold SQL on one actual sparse copy.

Accepts any rate/seed with a compatible schema. Reads databases read-only, does
not inject sparsity, never edits questions.jsonl, and keeps every question even
when its result is empty, times out, or fails. No LLM or JoinGR is required.
"""
import argparse
import json
from collections import Counter
from contextlib import ExitStack
from pathlib import Path

import duckdb

from sparse_gold_common import ROOT, read
from portable_sparse_gold import (FORMAT, affected, execute_reference, jsonl, load_questions,
                                  schema_columns, sha256, write_json, write_jsonl)


def observe(gold, db_dir, out=None, mode=None, rate=None, seed=None,
            reference=None, timeout=5, max_rows=100000, mask=None):
    manifest, questions = load_questions(gold)
    metadata_path = db_dir / 'condition.json'
    metadata = read(metadata_path) if metadata_path.exists() else {}
    actual = metadata.get('sparse_condition', {})
    context = {'dataset': manifest['dataset'], 'mode': mode, 'rate': rate, 'seed': seed}
    for key, value in actual.items():
        if key not in context:
            continue
        if context[key] is not None and context[key] != value:
            raise ValueError(f'{key} differs from the actual input condition.json')
        context[key] = value
    if any(context[k] is None for k in ('mode', 'rate', 'seed')):
        raise ValueError('Provide --mode, --rate, --seed when the database directory has no condition.json')
    if context['rate'] < 0 or context['rate'] > 1:
        raise ValueError('rate must be a fraction between 0 and 1')
    tag = f'{context["mode"]}_{context["rate"]:g}_s{context["seed"]}'
    out = out or gold / 'conditions' / tag
    if out.exists() and any(out.iterdir()):
        raise FileExistsError(f'{out} already contains observations; choose another --out')
    worklist = {d['db_id']: d for d in read(ROOT / 'out/filtered' / context['dataset'] / 'databases.json')}
    database_paths = {db: (db_dir / worklist[db]['duckdb_file']).resolve()
                      for db in {q['db_id'] for q in questions}}
    for path in database_paths.values():
        if not path.is_file():
            raise FileNotFoundError(f'Sparse input does not exist: {path}')
    fingerprints = {str(p): sha256(p) for p in sorted(set(database_paths.values()))}
    before_stats = {p: (p.stat().st_size, p.stat().st_mtime_ns) for p in set(database_paths.values())}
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
            impact = affected(question, context['mode'], sources, targets,
                              tables=question['gold_tables'], known=db_audit is not None, rate=context['rate'])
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
    report = {'format': FORMAT, 'dataset': manifest['dataset'], 'sparse_condition': context,
              'questions': len(questions), 'questions.jsonl_sha256': manifest['questions.jsonl_sha256'],
              'conditions.jsonl_sha256': sha256(out / 'conditions.jsonl'),
              'gold': str(gold.resolve()), 'database_sha256': fingerprints,
              'condition_metadata': metadata, 'timeout_seconds': timeout, 'max_rows': max_rows,
              'execution_status_counts': dict(stats),
              'empty_results': sum(r['zero_answer'] is True for r in observations),
              'potentially_affected': sum(r['impact']['potentially_affected'] is True for r in observations),
              'affected_unknown': sum(r['impact']['potentially_affected'] is None for r in observations),
              'reference': str(reference.resolve()) if reference else None,
              'reference_conditions_sha256': sha256(reference / 'conditions.jsonl') if reference else None,
              'changed_from_reference': sum(r['result_changed_from_reference'] is True for r in observations),
              'duckdb_version': duckdb.__version__,
              'notes': ['Every frozen question is retained, including execution failures and empty results.',
                        'zero_answer means an empty result set; a scalar COUNT(*)=0 is recorded separately.',
                        'Potential impact follows SQL column lineage; it does not assert a changed answer.',
                        'Exact multiset fingerprints preserve duplicates; floating tolerance and tie ordering are not adjudicated.']}
    write_json(out / 'manifest.json', report)
    print(json.dumps({'out': str(out), 'questions': len(questions), 'execution': dict(stats),
                      'empty_results': report['empty_results'], 'changed_from_reference': report['changed_from_reference']}), flush=True)
    return report


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--gold', type=Path, required=True)
    ap.add_argument('--db-dir', type=Path, required=True)
    ap.add_argument('--out', type=Path)
    ap.add_argument('--mode')
    ap.add_argument('--rate', type=float)
    ap.add_argument('--seed', type=int)
    ap.add_argument('--reference', type=Path, help='clean observation directory for result-change comparisons')
    ap.add_argument('--mask', type=Path, help='JSON: columns [[db,table,shown_column]], tables [[db,table]]')
    ap.add_argument('--timeout', type=float, default=5)
    ap.add_argument('--max-rows', type=int, default=100000)
    args = ap.parse_args()
    if args.timeout <= 0 or args.max_rows < 1:
        ap.error('timeout and max-rows must be positive')
    observe(args.gold.resolve(), args.db_dir.resolve(), args.out, args.mode, args.rate, args.seed,
            args.reference, args.timeout, args.max_rows, args.mask)


if __name__ == '__main__':
    main()
