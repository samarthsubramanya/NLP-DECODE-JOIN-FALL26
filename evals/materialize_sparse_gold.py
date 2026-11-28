"""Create full sparse DuckDB inputs matching a generated gold manifest.

Writes new files under --out; refuses to overwrite a database. Point the existing
pipeline at that directory with DECODE_JOIN_DUCKDB_DIR. Gold/query labels are not
copied into these pipeline inputs.
"""
import argparse
import json
from pathlib import Path

import duckdb

from sparse_gold_common import ROOT, column_names, read
from sparse_conditions import perturb, q


def copy_database(con, source, schema, tables, obfuscated, mode, rate, seed, audit):
    with duckdb.connect(str(source), read_only=True) as src:
        names = column_names(src, schema, tables, obfuscated)
    con.execute("ATTACH '" + str(source).replace("'", "''") + "' AS src (READ_ONLY)")
    con.execute(f'CREATE SCHEMA {q(schema)}')
    for t in tables:
        projection = ', '.join(f'{q(c)} AS {q(shown)}' for (table,c),shown in names.items() if table==t)
        con.execute(f'CREATE TABLE {q(schema)}.{q(t)} AS SELECT {projection} FROM src.{q(schema)}.{q(t)} ORDER BY rowid')
    columns = audit['target_columns'] if mode=='pk_null' else audit['source_columns']
    perturb(con,mode,rate,[(t,names[(t,c)]) for t,c in columns],tables,seed,schema=schema)
    con.execute('DETACH src')


def materialize(corpus, out, mode, rate, seed):
    manifest = read(Path(corpus)/'manifest.json')
    portable = manifest.get('format') == 'portable_sparse_nl_v1'
    if not portable and manifest['duckdb_version'] != duckdb.__version__:
        raise ValueError(f"Use DuckDB {manifest['duckdb_version']} to reproduce the gold's hash-selected rows")
    if not portable and ([mode,rate] not in manifest['points'] or seed not in manifest['seeds']):
        raise ValueError('Condition is not in the gold manifest')
    if not 0 <= rate <= 1:
        raise ValueError('rate must be a fraction between 0 and 1')
    dataset = manifest['dataset']
    worklist = {d['db_id']:d for d in read(ROOT/f'out/filtered/{dataset}/databases.json')}
    audits = manifest['databases']
    out = Path(out)
    files = {worklist[a['db_id']]['duckdb_file'] for a in audits}
    if any((out/f).exists() for f in files) or (out/'condition.json').exists():
        raise FileExistsError('Output already contains sparse inputs; choose a new directory')
    # Fail before creating outputs if any input snapshot is unavailable or changed.
    for audit in audits:
        source = Path(audit['source'])
        if not source.is_file() or source.stat().st_size!=audit['source_bytes']:
            raise ValueError(f'Source snapshot is missing or changed: {source}')
    out.mkdir(parents=True,exist_ok=True)
    for filename in sorted(files):
        destination = out/filename
        destination.parent.mkdir(parents=True, exist_ok=True)
        with duckdb.connect(str(destination)) as con:
            con.execute('SET threads=1')
            for audit in audits:
                db = worklist[audit['db_id']]
                if db['duckdb_file']!=filename:
                    continue
                if db['duckdb_schema']!=audit['schema']:
                    raise ValueError('Worklist schema differs from gold manifest')
                copy_database(con,Path(audit['source']),audit['schema'],db['tables'],
                              dataset.endswith('_obfuscated'),mode,rate,seed,audit)
    condition = {'sparse_condition': {'dataset':dataset,'mode':mode,'rate':rate,'seed':seed},
                 'provenance_manifest':str((Path(corpus)/'manifest.json').resolve()),'files':sorted(files),
                 'databases':[a['db_id'] for a in audits]}
    (out/'condition.json').write_text(json.dumps(condition,indent=2)+'\n')
    return condition


def main():
    ap=argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--gold',type=Path,required=True)
    ap.add_argument('--out',type=Path,required=True)
    ap.add_argument('--mode',required=True,choices=['clean','pk_null','fk_null','row_sample'])
    ap.add_argument('--rate',required=True,type=float)
    ap.add_argument('--seed',type=int,default=0)
    args=ap.parse_args()
    print(json.dumps(materialize(args.gold,args.out,args.mode,args.rate,args.seed)))


if __name__=='__main__':
    main()
