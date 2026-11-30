"""New gold questions that test the sparsity itself, built from a rebucket run.

The original gold never asks about missing data: on the original database a question
such as "how many loans point to an account that does not exist?" has the answer 0, so
nobody wrote it. On a sparse copy it is exactly what a model must handle. This script
writes such questions from the measured damage only (damage.json of a
rebucket_sparse_gold.py run), never from how the copy was made.

A join is used when, on every copy, rows on one side lost their partner (orphans grew)
and the other side's column is unique in the original (the referenced key). Templates:

  orphan_count       rows whose non-NULL reference has no partner
  missing_key        rows of the referenced table with no recorded key
  linked_share       percentage of rows that link to an existing partner
  linked_average     average of a measure over linked rows only
  not_in_trap        referenced rows that no row points to, where the reference column
                     has NULLs (NOT IN ... returns nothing; NOT EXISTS is right)
  two_hop_unlinked   rows that cannot be traced through an intermediate table

Each candidate runs on the original and on every copy. It is kept only if it succeeds
everywhere, is not empty, all NULL or zero on any copy, and its answer on some copy
differs from the original (so it measures the damage). A spread of up to --n questions
across templates and databases is written to <run>/sparsity_questions.jsonl in the
benchmark.jsonl format (subset "sparsity_targeted"), with the original answer and the
damage evidence. Report them separately from the original-derived benchmark.
"""
import argparse
import json
import random
import re
import sys
from collections import Counter, defaultdict
from contextlib import ExitStack
from pathlib import Path

import duckdb

sys.path.insert(0, str(Path(__file__).resolve().parent))
from rebucket_sparse_gold import Words, compact, degenerate, read_jsonl, write_jsonl
from sql_results import Names, execute, load_column_map, qi, same, schema_columns

TEMPLATES = ('orphan_count', 'missing_key', 'linked_share', 'linked_average', 'not_in_trap', 'two_hop_unlinked')
NUMERIC = ('INT', 'DOUBLE', 'REAL', 'FLOAT', 'DECIMAL', 'NUMERIC')
MEASURES = re.compile(r'amount|price|payment|balance|score|points|rating|salary|cost|duration|height|weight|'
                      r'reputation|views|enrollment|milliseconds|laps|age|value|capacity', re.I)


def connect(path):
    con = duckdb.connect(str(path), read_only=True)
    con.execute('SET threads=1')
    return con


def damaged_joins(damage):
    """{(db, child_end, parent_end)} where the child side's orphans grew on every copy."""
    per_copy = []
    for profile in damage.values():
        grown = set()
        for j in profile['joins']:
            if j.get('missing_in_sparse') or not j.get('damaged'):
                continue
            a, b = (tuple(e) for e in j['pair'])
            for i, (child, parent) in enumerate(((a, b), (b, a))):
                if j['orphans_sparse'][i] > j['orphans_original'][i]:
                    grown.add((j['db_id'], child, parent))
        per_copy.append(grown)
    return set.intersection(*per_copy) if per_copy else set()


def nulled_columns(damage):
    """{(db, table, column)} that gained NULLs on every copy."""
    per_copy = []
    for profile in damage.values():
        cols = set()
        for db, info in profile['databases'].items():
            for t in info['tables']:
                for c, r in (t.get('damaged_columns') or {}).items():
                    if r['nulls_sparse'] > r['nulls_original']:
                        cols.add((db, t['table'].lower(), c.lower()))
        per_copy.append(cols)
    return set.intersection(*per_copy) if per_copy else set()


class Schema:
    """names: optional readable overrides, {"db.table": noun, "db.table.column": phrase} (lowercase keys)."""

    def __init__(self, con, db, schema, vocab, names=None):
        self.db, self.schema = db, schema
        self.tables = schema_columns(con, schema)
        self.words = Words(self.tables, vocab)
        self.names = {k.lower(): v for k, v in (names or {}).items()}

    def ref(self, table):
        return f'{qi(self.schema)}.{qi(self.tables[table]["name"])}'

    def col(self, table, column):
        return qi(self.tables[table]['columns'][column][0])

    def noun(self, table):
        return self.names.get(f'{self.db}.{table}') or self.words.singular(self.words.table(table))

    def key(self, table, column):
        return self.names.get(f'{self.db}.{table}.{column}') or self.words.column(table, column)

    def a(self, phrase):
        return self.words.a(phrase) if phrase.split()[-1] not in ('id', 'code') else \
            ('an ' if phrase[:1].lower() in 'aeiou' else 'a ') + phrase

    def records(self, table):
        return f'{self.noun(table)} records'

    def has(self, table, column):
        return table in self.tables and column in self.tables[table]['columns']


def unique_in(con, s, table, column):
    c = s.col(table, column)
    n, d = con.execute(f'SELECT count({c}), count(DISTINCT {c}) FROM {s.ref(table)}').fetchone()
    return n > 0 and n == d


def measure(s, table, skip):
    for low, (name, dtype) in s.tables[table]['columns'].items():
        if low in skip or re.search(r'(^|_|\b)(id|code)$|id$', low) or not any(t in dtype.upper() for t in NUMERIC):
            continue
        if MEASURES.search(name):
            return low
    return None


def candidates(s, joins, nulled, con):
    out = []
    by_child = defaultdict(list)
    for (child, fk), (parent, pk) in joins:
        if not (s.has(child, fk) and s.has(parent, pk)) or child == parent or not unique_in(con, s, parent, pk):
            continue
        by_child[child].append((fk, parent, pk))
        C, P = s.ref(child), s.ref(parent)
        cfk, ppk = s.col(child, fk), s.col(parent, pk)
        link = f'EXISTS (SELECT 1 FROM {P} p WHERE p.{ppk} = c.{cfk})'
        rec, par, key = s.records(child), s.a(s.noun(parent)), s.key(child, fk)
        target = {'join': [[child, fk], [parent, pk]]}
        # A naive "fk NOT IN (SELECT pk FROM parent)" returns 0 once the referenced key has NULLs.
        trap = {'trap': 'NOT IN over a key column with NULLs returns 0'} if (s.db, parent, pk) in nulled else {}
        out.append(('orphan_count', {**target, **trap},
                    f'How many {rec} have {s.a(key)} that does not match any {s.noun(parent)} '
                    f'in the {s.noun(parent)} table?',
                    f'SELECT count(*) AS orphans FROM {C} c WHERE c.{cfk} IS NOT NULL AND NOT {link}'))
        out.append(('linked_share', target,
                    f'What percentage of {rec} can be linked to an existing {s.noun(parent)} through their {key}? '
                    'Count records with no recorded value as not linked. Round to two decimal places.',
                    f'SELECT round(100.0 * count(*) FILTER (WHERE {link}) / count(*), 2) AS linked_pct FROM {C} c'))
        m = measure(s, child, {fk})
        if m:
            mc, mw = s.col(child, m), s.key(child, m)
            out.append(('linked_average', {**target, 'measure': [child, m]},
                        f'What is the average {mw} of {rec} that link to {par} existing in the '
                        f'{s.noun(parent)} table? Round to two decimal places.',
                        f'SELECT round(avg(c.{mc}), 2) AS avg_{re.sub(r"[^a-z0-9]+", "_", m)} FROM {C} c WHERE {link}'))
        if (s.db, child, fk) in nulled:
            out.append(('not_in_trap', {**target, 'trap': 'NOT IN over a column with NULLs returns nothing'},
                        f'How many {s.records(parent)} with a recorded {s.key(parent, pk)} are not referenced '
                        f'by any {s.noun(child)} record?',
                        f'SELECT count(*) AS unreferenced FROM {P} p WHERE p.{ppk} IS NOT NULL AND NOT EXISTS '
                        f'(SELECT 1 FROM {C} c WHERE c.{cfk} = p.{ppk})'))
    for (child, fk), (parent, pk) in joins:
        for fk2, top, pk2 in by_child.get(parent, []):
            if top in (child, parent) or not s.has(child, fk):
                continue
            C, M, T = s.ref(child), s.ref(parent), s.ref(top)
            out.append(('two_hop_unlinked', {'join': [[child, fk], [parent, pk]], 'then': [[parent, fk2], [top, pk2]]},
                        f'How many {s.records(child)} cannot be traced to {s.a(s.noun(top))} through their '
                        f'{s.noun(parent)}? Count records with no recorded link as untraceable.',
                        f'SELECT count(*) AS untraceable FROM {C} c WHERE NOT EXISTS (SELECT 1 FROM {M} m JOIN {T} t '
                        f'ON t.{s.col(top, pk2)} = m.{s.col(parent, fk2)} WHERE m.{s.col(parent, pk)} = c.{s.col(child, fk)})'))
    for db, table, column in sorted(nulled):
        if db != s.db or not s.has(table, column) or not unique_in(con, s, table, column):
            continue
        if not any(p == (table, column) for _, p in joins):
            continue   # only keys that something refers to
        out.append(('missing_key', {'column': [table, column]},
                    f'How many {s.records(table)} have no recorded {s.key(table, column)}?',
                    f'SELECT count(*) AS missing FROM {s.ref(table)} WHERE {s.col(table, column)} IS NULL'))
    return out


def evidence(damage, db, target):
    out = {}
    pairs = []
    if 'join' in target:
        pairs.append(target['join'])
    if 'then' in target:
        pairs.append(target['then'])
    for name, profile in damage.items():
        rows = []
        for pair in pairs:
            key = sorted(tuple(e) for e in pair)
            for j in profile['joins']:
                if j['db_id'] == db and sorted(tuple(e) for e in j['pair']) == key:
                    rows.append({'pair': j['pair'], 'orphans_original': j.get('orphans_original'),
                                 'orphans_sparse': j.get('orphans_sparse')})
        if 'column' in target:
            table, column = target['column']
            for t in profile['databases'].get(db, {}).get('tables', []):
                if t['table'].lower() == table:
                    for c, r in (t.get('damaged_columns') or {}).items():
                        if c.lower() == column:
                            rows.append({'column': [t['table'], c], 'nulls_original': r['nulls_original'],
                                         'nulls_sparse': r['nulls_sparse']})
        out[name] = rows
    return out


WHY = {
    'orphan_count': 'References to rows that no longer exist; usually 0 on the original, so no original question asks '
                    'it. When the referenced key has NULLs, the natural NOT IN query returns 0 (see target.trap).',
    'missing_key': 'Keys that are missing on the copy; 0 on the original.',
    'linked_share': 'How much of a table is still reachable through a damaged join; 100% or fixed on the original.',
    'linked_average': 'An aggregate that silently changes when an inner join drops unmatched rows.',
    'not_in_trap': 'NOT IN over a column with NULLs returns nothing; only NOT EXISTS (or IS NOT NULL) gives the answer.',
    'two_hop_unlinked': 'Damage that propagates through an intermediate table.',
}


def number(result):
    try:
        value = result['sample_rows'][0][0]
        return float(next(iter(value.values())) if isinstance(value, dict) else value)
    except (IndexError, KeyError, TypeError, ValueError, StopIteration):
        return None


def effect(r_o, results):
    """Largest relative change of the scalar answer across copies (1.0 when not numeric)."""
    o = number(r_o)
    values = [number(r) for r in results.values()]
    if o is None or None in values:
        return 1.0
    return max(abs(v - o) for v in values) / max(abs(o), 1.0)


def generate(run, n=15, per_db=2, timeout=10, seed=0, out=None, names=None, min_effect=0.01):
    run = Path(run)
    names = json.loads(Path(names).read_text()) if names else {}
    manifest = json.loads((run / 'manifest.json').read_text())
    damage = json.loads((run / 'damage.json').read_text())
    databases = {d['db_id']: d['duckdb_schema'] for d in json.loads(Path(manifest['databases']).read_text())}
    # damage.json lowercases db ids (FIBEN -> fiben); accept either spelling
    databases.update({k.lower(): v for k, v in list(databases.items()) if k.lower() not in databases})
    vocab = defaultdict(set)
    for q in read_jsonl(manifest['gold']):
        vocab[q['db_id']] |= set(re.findall(r'[a-z]+', (q.get('question') or '').lower()))
    joins, nulled = damaged_joins(damage), nulled_columns(damage)
    copies = [c['name'] for c in manifest['copies']]
    kept, report = [], Counter()
    with ExitStack() as stack:
        original = stack.enter_context(connect(manifest['original']['path']))
        cons = {c['name']: stack.enter_context(connect(c['path'])) for c in manifest['copies']}
        # Questions are written with the reference's real names and translated per file.
        reference_path = (manifest.get('reference') or manifest['original'])['path']
        reference = original if reference_path == manifest['original']['path'] else \
            stack.enter_context(connect(reference_path))
        used = sorted(db for db in {j[0] for j in joins} | {c[0] for c in nulled} if db in databases)
        ref_tables = {db: schema_columns(reference, databases[db]) for db in used}
        column_map = load_column_map(manifest.get('column_map'))
        files = {'original': Names(original, {db: databases[db] for db in used}, ref_tables, column_map)}
        files.update({k: Names(con, {db: databases[db] for db in used}, ref_tables, column_map)
                      for k, con in cons.items()})
        for db in used:
            schema = Schema(reference, db, databases[db], vocab[db], names)
            pairs = [(c, p) for d, c, p in sorted(joins) if d == db]   # sorted: set order varies per process
            for template, target, question, sql in candidates(schema, pairs, nulled, reference):
                report['candidates'] += 1
                r_o = execute(original, files['original'].sql(sql, db), timeout)
                results = {name: execute(con, files[name].sql(sql, db), timeout) for name, con in cons.items()}
                if r_o['status'] != 'ok' or any(r['status'] != 'ok' for r in results.values()):
                    report['failed'] += 1
                    continue
                if any(degenerate(r) for r in results.values()):
                    report['degenerate_on_copy'] += 1
                    continue
                if all(same(r_o, r, False) for r in results.values()):
                    report['same_as_original'] += 1
                    continue
                size = effect(r_o, results)
                if size < min_effect:
                    report['effect_too_small'] += 1
                    continue
                renamed = {k: files[k].sql(sql, db) for k in cons if files[k].renames.get(db)}
                kept.append({'db_id': db, 'template': template, 'target': target, 'question': question,
                             'effect': round(size, 4),
                             'gold_sql': sql, **({'gold_sql_on_copy': renamed} if renamed else {}),
                             'original_result': compact(r_o),
                             'expected_results': {k: compact(v) for k, v in results.items()},
                             'buckets': {k: 'sparsity_targeted' for k in copies}})
    report['valid'] = len(kept)
    chosen = select(kept, n, per_db, seed)
    rows = []
    for i, item in enumerate(chosen, 1):
        rows.append({'query_id': f'sparse_{i:03d}_{item["template"]}', 'subset': 'sparsity_targeted',
                     'how_made': 'generated', 'ordered_comparison': False, 'flags': {}, **item,
                     'why': WHY[item['template']], 'evidence': evidence(damage, item['db_id'], item['target']),
                     'provenance': {'original': manifest['original'], 'copies': manifest['copies'],
                                    'run': str(run.resolve()), 'from': 'damage.json'}})
    out = Path(out) if out else run / 'sparsity_questions.jsonl'
    write_jsonl(out, rows)
    return {**report, 'written': len(rows), 'valid_by_template': dict(Counter(k['template'] for k in kept)),
            'by_template': dict(Counter(r['template'] for r in rows)),
            'by_db': dict(Counter(r['db_id'] for r in rows)), 'out': str(out)}


def select(items, n, per_db, seed):
    """Round-robin over templates, at most per_db per database, largest effect first (seeded ties)."""
    rng = random.Random(seed)
    pools = defaultdict(list)
    for item in items:
        pools[item['template']].append(item)
    for pool in pools.values():
        rng.shuffle(pool)
        pool.sort(key=lambda item: -min(item['effect'], 1.0))
    chosen, per, seen = [], Counter(), set()
    progress = True
    while len(chosen) < n and progress:
        progress = False
        for template in TEMPLATES:
            for i, item in enumerate(pools.get(template, [])):
                key = json.dumps(item['target'], sort_keys=True)
                if per[item['db_id']] < per_db and key + template not in seen:
                    chosen.append(pools[template].pop(i))
                    per[item['db_id']] += 1
                    seen.add(key + template)
                    progress = True
                    break
            if len(chosen) >= n:
                break
    return chosen


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--run', required=True, help='output folder of rebucket_sparse_gold.py')
    ap.add_argument('--n', type=int, default=15)
    ap.add_argument('--per-db', type=int, default=2)
    ap.add_argument('--timeout', type=float, default=10)
    ap.add_argument('--seed', type=int, default=0)
    ap.add_argument('--out')
    ap.add_argument('--names', help='JSON of readable names: {"db.table": noun, "db.table.column": phrase}')
    ap.add_argument('--min-effect', type=float, default=0.01,
                    help='minimum relative change of a numeric answer versus the original')
    args = ap.parse_args()
    print(json.dumps(generate(args.run, args.n, args.per_db, args.timeout, args.seed, args.out, args.names,
                              args.min_effect), indent=1))


if __name__ == '__main__':
    main()
