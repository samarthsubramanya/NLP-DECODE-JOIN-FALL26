"""New gold questions for a sparse copy of one of our five benchmarks, in one command.

    python evals/make_sparse_gold.py --dataset bird --setting stripped \
        --sparse-db out/sparse_runs/bird_stripped/pk_null_0.1_s0/databases/decode_join_bird_dev_stripped.duckdb

    python evals/make_sparse_gold.py --dataset spider --setting obfuscated \
        --sparse-db sparse/spider_obf_pk_null_s0.duckdb sparse/spider_obf_pk_null_s1.duckdb --validate

--dataset   bird | spider | beaver | kaggledbqa | fiben
--setting   documented | stripped | obfuscated (which variant was sparsified)
--sparse-db one or more sparse copies; each a local path, or a file name in the Hugging Face
            dataset repo (--hf-repo, default SuhxsReddy/decode-join-duckdb)

Steps (each one is also its own script):
  1. gold      the original gold NL/SQL kept by out/filtered/<dataset>[_<setting>] (gold SQL reads
               2+ tables), via export_gold.py; reused from <out-root>/gold.jsonl when present
  2. rebucket  re-check every gold query on the original and on each copy, measure the damage,
               bucket, write benchmark.jsonl (rebucket_sparse_gold.py); reworded ambiguous
               items go to rewritten.jsonl only, unless --include-rewritten
  3. sparsity  new questions about the missing data (sparsity_questions.py)
  4. validate  optional (--validate): grader validation with known-correct/wrong predictions

Databases are found by file name in this order: an existing path; $DECODE_JOIN_DUCKDB_DIR or
../data/decode-join-duckdb; data/<dataset>/; else downloaded from the Hugging Face repo.
  original   the variant's own file (the summary's db_file), or --original-db
  reference  the file whose real column names the gold SQL uses: the documented file for the
             obfuscated setting (its columns are col_NNN by position), else the original
  questions  the documented file, which stores the original questions (export only)

Outputs go to <out-root>/<name>/ (default out/sparse_gold/<dataset>_<setting>/<name>, name taken
from the first copy): benchmark.jsonl (+ gold_sql_on_copy when column names differ),
sparsity_questions.jsonl, items.jsonl, rewritten.jsonl, review.jsonl, damage.json, manifest.json.
"""
import argparse
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'evals'))
sys.path.insert(0, str(ROOT / 'src'))

DATASETS = ('bird', 'spider', 'beaver', 'kaggledbqa', 'fiben')
SETTINGS = ('documented', 'stripped', 'obfuscated')
HF_REPO = 'SuhxsReddy/decode-join-duckdb'


def variant(dataset, setting):
    return dataset if setting == 'documented' else f'{dataset}_{setting}'


def locate(name, dataset, hf_repo=HF_REPO, revision=None):
    """A local path for a DuckDB given as a path or a bare file name (downloads as a last resort)."""
    path = Path(name).expanduser()
    if path.is_file():
        return path.resolve()
    candidates = [Path(os.environ.get('DECODE_JOIN_DUCKDB_DIR') or ROOT.parent / 'data' / 'decode-join-duckdb') / name,
                  ROOT / 'data' / dataset / name, ROOT / 'data' / dataset / Path(name).name]
    for candidate in candidates:
        if candidate.is_file():
            return candidate.resolve()
    if os.environ.get('HF_HUB_OFFLINE') == '1':
        sys.exit(f'{name}: not found locally ({", ".join(str(c) for c in candidates)}) and HF_HUB_OFFLINE=1')
    from huggingface_hub import hf_hub_download
    print(f'downloading {name} from {hf_repo}', flush=True)
    return Path(hf_hub_download(repo_id=hf_repo, filename=name, repo_type='dataset', revision=revision)).resolve()


def plan(args):
    """Resolve every input; returns a dict of paths (nothing is run)."""
    name = variant(args.dataset, args.setting)
    summary_path = ROOT / 'out' / 'filtered' / name / 'summary.json'
    if not summary_path.exists():
        sys.exit(f'{summary_path} not found: no filtered work list for {name}')
    summary = json.loads(summary_path.read_text())
    settings = summary['settings']
    databases = summary_path.parent / 'databases.json'
    find = lambda f: locate(f, args.dataset, args.hf_repo, args.hf_revision)

    documented_file = settings.get('questions_db_file') or settings['db_file']
    original = find(args.original_db or settings['db_file'])
    if args.reference_db:
        reference = find(args.reference_db)
    elif args.setting == 'obfuscated':
        reference = find(documented_file)
    else:
        reference = None   # the original has the real names
    copies = [find(c) for c in args.sparse_db]
    if original in copies:
        sys.exit('a sparse copy is the original file itself')

    out_root = Path(args.out_root) if args.out_root else ROOT / 'out' / 'sparse_gold' / name
    first = copies[0]
    run_name = args.name or (first.parent.parent.name if first.parent.name == 'databases' else first.stem)
    names = Path(args.names) if args.names else ROOT / 'evals' / f'sparsity_names_{args.dataset}.json'
    return {'variant': name, 'summary': summary_path, 'databases': databases, 'original': original,
            'reference': reference, 'questions_db': args.questions_db or documented_file, 'copies': copies,
            'gold': Path(args.gold) if args.gold else out_root / 'gold.jsonl', 'out': out_root / run_name,
            'names': names if names.exists() else None, 'kept': summary['kept']}


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--dataset', required=True, choices=DATASETS)
    ap.add_argument('--setting', default='stripped', choices=SETTINGS, help='variant that was sparsified')
    ap.add_argument('--sparse-db', nargs='+', required=True, help='sparse copies: local paths or Hugging Face file names')
    ap.add_argument('--original-db', help="path or file name of the unsparsified variant (default: the summary's db_file)")
    ap.add_argument('--reference-db', help='file with the real column names (default: documented file if obfuscated)')
    ap.add_argument('--questions-db', help='file that stores the original questions (default: the documented file)')
    ap.add_argument('--gold', help='use this gold JSONL instead of exporting (e.g. KaggleDBQA without questions.jsonl)')
    ap.add_argument('--column-map', help='labels.py-format mapping.json when names differ other than col_NNN by position')
    ap.add_argument('--out-root', help='default out/sparse_gold/<dataset>[_<setting>]')
    ap.add_argument('--name', help='run folder name (default: from the first sparse copy)')
    ap.add_argument('--hf-repo', default=HF_REPO)
    ap.add_argument('--hf-revision')
    ap.add_argument('--timeout', type=float, default=5, help='seconds per query')
    ap.add_argument('--max-rows', type=int, default=100000)
    ap.add_argument('--partly-degenerate', action='store_true')
    ap.add_argument('--include-rewritten', action='store_true',
                    help='also put reworded ambiguous items in benchmark.jsonl (default: left out)')
    ap.add_argument('--sparsity-questions', type=int, default=15, help='how many to generate; 0 to skip')
    ap.add_argument('--sparsity-per-db', type=int, default=2)
    ap.add_argument('--names', help='readable names for sparsity questions (default evals/sparsity_names_<dataset>.json)')
    ap.add_argument('--validate', action='store_true', help='also run grader validation (slow)')
    ap.add_argument('--dry-run', action='store_true', help='print the resolved inputs and stop')
    args = ap.parse_args()

    p = plan(args)
    show = lambda v: [str(x) for x in v] if isinstance(v, list) else (str(v) if v is not None else None)
    print(json.dumps({k: show(v) for k, v in p.items()}, indent=1), flush=True)
    if args.dry_run:
        return

    import export_gold
    import rebucket_sparse_gold
    import sparsity_questions
    import validate_grader

    if not p['gold'].exists():
        rows, source = export_gold.export_filtered(p['summary'], locate(p['questions_db'], args.dataset,
                                                                        args.hf_repo, args.hf_revision))
        p['gold'].parent.mkdir(parents=True, exist_ok=True)
        with p['gold'].open('w') as stream:
            for row in rows:
                stream.write(json.dumps(row, ensure_ascii=False) + '\n')
        print(f'gold: {len(rows)} multi-table questions from {source} -> {p["gold"]}', flush=True)
    else:
        print(f'gold: reusing {p["gold"]}', flush=True)

    rebucket_sparse_gold.rebucket(p['gold'], p['databases'], p['original'], p['copies'], p['out'],
                                  args.timeout, args.max_rows, partly_degenerate=args.partly_degenerate,
                                  reference_db=p['reference'], column_map=args.column_map,
                                  include_rewritten=args.include_rewritten)
    if args.sparsity_questions:
        print(json.dumps(sparsity_questions.generate(p['out'], args.sparsity_questions, args.sparsity_per_db,
                                                     names=p['names']), indent=1), flush=True)
    if args.validate:
        report = validate_grader.validate(p['out'])
        validate_grader.print_table(report)
    print(f'done: {p["out"]}')


if __name__ == '__main__':
    main()
