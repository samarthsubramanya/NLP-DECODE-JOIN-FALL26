"""Freeze original benchmark NL/SQL pairs for arbitrary corresponding sparse copies.

No sparsity rate, seed, query answer, or pipeline prediction selects questions.
Outputs one immutable corpus per stripped/obfuscated variant. Generate observations
later with observe_sparse_nl_gold.py.
"""
import argparse
import json
import sys
from collections import Counter
from pathlib import Path

import duckdb

from sparse_gold_common import (BASES, ROOT, canonical_relationships, local_database,
                               perturbation_columns, read, sql_relationships, stable_id)
from portable_sparse_gold import (FORMAT, execute_reference, prepare_sql, render_question,
                                  schema_columns, sha256, write_json, write_jsonl)

sys.path.insert(0, str(ROOT / 'src'))
from filter_for_multitable_datasets import load_questions  # noqa: E402


def inputs(base, settings, con):
    """Read the same sources as the existing multi-table filter, without downloads."""
    filtered = ROOT / 'out/filtered' / base / 'questions.jsonl'
    if filtered.exists():
        for line in filtered.read_text().splitlines():
            row = json.loads(line)
            yield {'db_id': row['db_id'], 'question': row['question'], 'sql': row['gold_sql'],
                   'source': row['source'], 'source_id': row['question_id'],
                   'dialect': row.get('dialect') or ('postgres' if base == 'fiben' else None)}
        return
    if base == 'kaggledbqa':
        path = ROOT / 'data/kaggledbqa/questions.jsonl'
        if not path.exists():
            raise FileNotFoundError(f'Missing original KaggleDBQA pairs: {path}')
        for line in path.read_text().splitlines():
            row = json.loads(line)
            yield {'db_id': row['db_id'], 'question': row['question'], 'sql': row['query'],
                   'source': row['source_url'], 'source_id': row['source_id'],
                   'source_blob_sha': row['source_blob_sha'], 'dialect': 'sqlite'}
        return
    for source in settings['questions']:
        resolved = source
        if not source.startswith(('stored:', 'duckdb:')) and not Path(source).exists():
            resolved = str(ROOT / source)
        for index, row in enumerate(load_questions(resolved, con)):
            yield {'db_id': row.get(settings['db_field']) if settings.get('db_field') else settings.get('default_db'),
                   'question': row.get(settings['question_field']), 'sql': row.get(settings['sql_field']),
                   'source': source, 'source_id': row.get(settings.get('id_field')) if settings.get('id_field') else index,
                   'dialect': settings.get('dialect') or ('postgres' if base == 'fiben' else None)}


def freeze(out, questions, rejected, manifest):
    out.mkdir(parents=True, exist_ok=True)
    payload = ''.join(json.dumps(row, ensure_ascii=False, sort_keys=True) + '\n' for row in questions)
    question_path = out / 'questions.jsonl'
    if question_path.exists():
        if question_path.read_text() != payload:
            raise FileExistsError(f'{out} is frozen; choose a new --out to version a changed question set')
        existing = read(out / 'manifest.json')
        if existing.get('questions.jsonl_sha256') != sha256(question_path) or existing['dataset'] != manifest['dataset']:
            raise ValueError(f'{out} has a damaged frozen manifest; choose a new versioned --out')
        print(f'{manifest["dataset"]}: already frozen ({len(questions)} original questions)', flush=True)
        return
    question_path.write_text(payload)
    write_jsonl(out / 'rejected.jsonl', rejected)
    manifest['questions.jsonl_sha256'] = sha256(question_path)
    write_json(out / 'manifest.json', manifest)


def build(base, out, db_dir=None, bind_timeout=5):
    settings = read(ROOT / 'out/filtered' / base / 'summary.json')['settings']
    dbs = read(ROOT / 'out/filtered' / base / 'databases.json')
    db_by_id = {d['db_id'].lower(): d for d in dbs}
    questions = {'stripped': [], 'obfuscated': []}
    rejected = []
    source = local_database(settings['db_file'], db_dir)
    with duckdb.connect(str(source), read_only=True) as con:
        con.execute('SET threads=2')
        schemas = {d['db_id']: schema_columns(con, d['duckdb_schema']) for d in dbs}
        audits = []
        for db in dbs:
            rels, _ = canonical_relationships(con, db['duckdb_schema'], db['tables'], sql_relationships(con, base, db))
            sources, targets = perturbation_columns(con, db['duckdb_schema'], rels)
            audits.append({'db_id': db['db_id'], 'schema': db['duckdb_schema'], 'source': str(source),
                           'source_bytes': source.stat().st_size, 'source_columns': sorted(sources),
                           'target_columns': sorted(targets)})
        for index, row in enumerate(inputs(base, settings, con)):
            try:
                if not row['question'] or not row['question'].strip() or not row['sql']:
                    raise ValueError('missing_question_or_sql')
                db = db_by_id.get(str(row['db_id']).lower())
                if db is None:
                    raise ValueError('unknown_database')
                columns = schemas[db['db_id']]
                tree = prepare_sql(row['sql'], row['dialect'], columns, db['duckdb_schema'])
                named = render_question(tree, columns, db['duckdb_schema'], db['db_id'])
                if len(named['gold_tables']) < 2:
                    raise ValueError('fewer_than_two_tables')
                # Bind the canonical query without evaluating/choosing its answer.
                bound = execute_reference(con, 'EXPLAIN ' + named['gold_sql'], bind_timeout)
                if bound['status'] != 'ok':
                    raise ValueError('clean_bind_' + bound['status'] + ': ' + bound.get('error', ''))
                qid = f'{base}:nl:{stable_id([row["source"], row["source_id"], db["db_id"], row["question"], row["sql"]])}'
                flags = []
                if any(word in row['question'].lower().split() for word in ('all', 'every', 'each')):
                    flags.append('completeness_wording_review')
                common = {'query_id': qid, 'db_id': db['db_id'], 'question': row['question'],
                          'category': 'benchmark_nl', 'original_sql': row['sql'], 'original_dialect': row['dialect'],
                          'source': row['source'], 'source_id': row['source_id'],
                          'semantic_policy': 'original benchmark SQL over the available records; no join rewrites',
                          'semantic_review_flags': flags}
                if row.get('source_blob_sha'):
                    common['source_blob_sha'] = row['source_blob_sha']
                for variant in questions:
                    labels = named if variant == 'stripped' else render_question(
                        tree, columns, db['duckdb_schema'], db['db_id'], obfuscated=True)
                    questions[variant].append({**common, **labels, 'dataset': f'{base}_{variant}'})
            except Exception as error:
                if isinstance(error, (KeyboardInterrupt, MemoryError)):
                    raise
                reason = str(error).splitlines()[0]
                rejected.append({**row, 'reason': reason[:1500]})
            if (index + 1) % 500 == 0:
                print(f'{base}: {index+1} checked; {len(questions["stripped"])} kept', flush=True)
    for variant, rows in questions.items():
        if not rows:
            raise ValueError(f'No portable questions could be built for {base}')
        dataset = f'{base}_{variant}'
        manifest = {'format': FORMAT, 'dataset': dataset, 'benchmark': base, 'duckdb_version': duckdb.__version__,
                    'questions': len(rows), 'rejected': len(rejected),
                    'rejection_reasons': dict(Counter(r['reason'].split(':')[0] for r in rejected)),
                    'join_evaluable_questions': sum(r['joins_evaluable'] for r in rows),
                    'semantic_review_flagged_questions': sum(bool(r['semantic_review_flags']) for r in rows),
                    'selection': 'original NL; at least two resolved base tables; SQL qualifies and binds on documented data; no sparse-answer filtering',
                    'semantics': 'inherits original benchmark SQL; completeness flags require domain review before making stronger NL semantic claims',
                    'conditions': 'generated separately from any actual corresponding sparse database; rates and seeds are unrestricted',
                    'databases': audits,
                    'schema': {db: cols for db, cols in schemas.items()},
                    'limitations': ['no automatic natural-language rewrites or semantic review',
                                    'join metrics apply only to fully representable equality-join labels',
                                    'result fingerprints are exact multisets; ordering/tolerance need separate evaluation']}
        freeze(out / dataset, rows, rejected, manifest)
        print(f'{dataset}: {len(rows)} original NL pairs; {len(rejected)} rejected; '
              f'{manifest["join_evaluable_questions"]} eligible for join scoring', flush=True)


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--datasets', nargs='+', choices=BASES, default=list(BASES))
    ap.add_argument('--out', type=Path, default=ROOT / 'out/sparse_filtered')
    ap.add_argument('--db-dir')
    ap.add_argument('--bind-timeout', type=float, default=5)
    args = ap.parse_args()
    if args.bind_timeout <= 0:
        ap.error('bind-timeout must be positive')
    for base in args.datasets:
        build(base, args.out.resolve(), args.db_dir, args.bind_timeout)


if __name__ == '__main__':
    main()
