"""Write a benchmark's original gold NL/SQL as generic JSONL for rebucket_sparse_gold.py.

Each output row is {id, db_id, question, sql, dialect} plus `evidence` when the
benchmark has it.

With --summary out/filtered/<dataset>/summary.json, only the questions that filter kept
(gold SQL reading 2+ tables) are exported: from the questions.jsonl next to the summary,
or, when that file is missing (it is not committed), by re-running the filter with the
summary's own settings into a temporary folder. The re-run must keep exactly the
summary's `kept` count, otherwise the export stops (e.g. KaggleDBQA, whose committed
list was edited by hand). --all exports every question of the source instead.

    python evals/export_gold.py --summary out/filtered/bird_stripped/summary.json \
        --out out/sparse_gold/bird/gold.jsonl
"""
import argparse
import json
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'src'))
from filter_for_multitable_datasets import connect, load_questions  # noqa: E402
import filter_for_multitable_datasets as multitable  # noqa: E402


def filtered(summary_path, db_file=None):
    """Rows kept by the multi-table filter, in that filter's questions.jsonl format.
    db_file: a local DuckDB with the same tables, used for the re-run in place of the
    summary's (bare) file names."""
    summary = json.loads(Path(summary_path).read_text())
    kept = Path(summary_path).parent / 'questions.jsonl'
    if kept.exists():
        rows = [json.loads(line) for line in kept.open() if line.strip()]
        source = str(kept)
    else:
        with tempfile.TemporaryDirectory() as tmp:
            settings = {**summary['settings'], 'out': tmp}
            if db_file:
                settings.update(db_file=str(db_file), questions_db_file=str(db_file))
            multitable.run(argparse.Namespace(**settings))
            rows = [json.loads(line) for line in open(Path(tmp) / 'questions.jsonl') if line.strip()]
        source = f're-run of the filter with {summary_path} settings'
    if len(rows) != summary['kept']:
        sys.exit(f'{source}: {len(rows)} questions, but {summary_path} says kept={summary["kept"]}; '
                 'provide the committed questions.jsonl')
    return rows, summary, source


def export_filtered(summary_path, db_file=None):
    rows, summary, source = filtered(summary_path, db_file)
    out = []
    for r in rows:
        row = {'id': str(r['question_id']), 'db_id': str(r['db_id']), 'question': r.get('question') or '',
               'sql': r['gold_sql'], 'dialect': r.get('dialect') or summary['settings'].get('dialect'),
               'num_gold_tables': r.get('num_gold_tables')}
        evidence = (r.get('extra') or {}).get('evidence')
        if evidence:
            row['evidence'] = evidence
        out.append(row)
    return out, source


def export(sources, db_file, sql_field, db_field, question_field, id_field, dialect, default_db=None):
    con = connect(str(db_file)) if db_file else None
    rows, seen = [], set()
    for source in sources:
        for i, record in enumerate(load_questions(source, con)):
            sql = record.get(sql_field)
            if not sql:
                continue
            rid = str(record.get(id_field, i)) if id_field else str(i)
            if rid in seen:
                rid = f'{Path(source).name}:{rid}'
            seen.add(rid)
            row = {'id': rid, 'db_id': str(record.get(db_field) or default_db or ''),
                   'question': record.get(question_field, ''), 'sql': sql, 'dialect': dialect}
            if record.get('evidence'):
                row['evidence'] = record['evidence']
            rows.append(row)
    return rows


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--summary', type=Path, help='out/filtered/<dataset>/summary.json to take settings from')
    ap.add_argument('--questions', nargs='+', help='question sources (file, duckdb:<table>, stored:<schema>/<path>)')
    ap.add_argument('--db-file', type=Path,
                    help='local DuckDB holding the questions and tables (overrides the summary\'s file names)')
    ap.add_argument('--all', action='store_true',
                    help='with --summary: export every question of the source, not only the filter\'s kept ones')
    ap.add_argument('--sql-field')
    ap.add_argument('--db-field')
    ap.add_argument('--question-field')
    ap.add_argument('--id-field')
    ap.add_argument('--dialect')
    ap.add_argument('--out', type=Path, required=True)
    args = ap.parse_args()
    if args.out.exists():
        sys.exit(f'{args.out} exists; choose another --out')
    source = None
    if args.summary and not args.all and not args.questions:
        rows, source = export_filtered(args.summary, args.db_file)
    else:
        settings = json.loads(args.summary.read_text())['settings'] if args.summary else {}
        pick = lambda flag, key, default=None: flag if flag is not None else settings.get(key, default)
        sources = pick(args.questions, 'questions')
        if not sources:
            ap.error('give --summary or --questions')
        db_file = args.db_file or settings.get('questions_db_file') or settings.get('db_file')
        rows = export(sources, db_file, pick(args.sql_field, 'sql_field', 'sql'),
                      pick(args.db_field, 'db_field', 'db_id'), pick(args.question_field, 'question_field', 'question'),
                      pick(args.id_field, 'id_field'), pick(args.dialect, 'dialect'), settings.get('default_db'))
    if args.out.exists():
        sys.exit(f'{args.out} exists; choose another --out')
    args.out.parent.mkdir(parents=True, exist_ok=True)
    with args.out.open('w') as stream:
        for row in rows:
            stream.write(json.dumps(row, ensure_ascii=False) + '\n')
    print(json.dumps({'out': str(args.out), 'questions': len(rows), 'source': source or 'unfiltered source'}))


if __name__ == '__main__':
    main()
