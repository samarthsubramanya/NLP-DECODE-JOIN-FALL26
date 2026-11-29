"""Damage profile: how a sparse copy differs from its original, measured from the data only.

Needs nothing about how the copy was made. For every table of the given schemas:

  schema      dropped / added tables and columns (case-insensitive names)
  rows        row counts before and after
  alignment   how rows of the two copies are paired, chosen by the data:
                key    a column that is unique and non-NULL in the original and pairs
                       the most rows (re-ordered copies still align)
                rowid  same physical position, when row counts match and most columns agree
                       on most rows; used when it pairs more rows than any key does
                       (e.g. the only key column was itself nulled)
                none   counts only
  columns     per column: NULLs before/after, and over paired rows NULLs added,
              values changed (non-NULL to another value) and NULLs removed

Equality joins taken from the gold SQL are also measured: orphans are rows whose
non-NULL join value has no partner on the other side. A join whose orphan count
grew is damaged even when alignment could not pair the rows.

A column is damaged if it was dropped, gained NULLs, or changed values. A table is
reduced if it lost rows and enlarged if it gained rows.
"""
import math

import duckdb

from sql_results import qi, real_names, schema_columns

MAX_KEY_CANDIDATES = 4


def attach(original, sparse):
    con = duckdb.connect()
    con.execute('SET threads=1')
    con.execute(f"ATTACH '{str(original).replace(chr(39), chr(39) * 2)}' AS o (READ_ONLY)")
    con.execute(f"ATTACH '{str(sparse).replace(chr(39), chr(39) * 2)}' AS s (READ_ONLY)")
    return con


def ref(side, schema, table):
    return f'{side}.{qi(schema)}.{qi(table)}'


def differs(a, b, type_a, type_b):
    if type_a == type_b:
        return f'{a} IS DISTINCT FROM {b}'
    return f'CAST({a} AS VARCHAR) IS DISTINCT FROM CAST({b} AS VARCHAR)'


def align(con, schema, t_o, t_s, shared, rows_o, rows_s):
    """Pick the pairing of original and sparse rows that pairs the most rows."""
    best = {'method': 'none', 'key': None, 'aligned_rows': 0, 'join': None, 'where': None}
    if not rows_o or not rows_s:
        return best
    o, s = ref('o', schema, t_o), ref('s', schema, t_s)
    stats = con.execute('SELECT ' + ', '.join(f'count({qi(v[0][0])}), count(DISTINCT {qi(v[0][0])})'
                                              for v in shared.values()) + f' FROM {o}').fetchone()
    candidates = [name for i, name in enumerate(shared) if stats[2 * i] == rows_o and stats[2 * i + 1] == rows_o]
    for name in candidates[:MAX_KEY_CANDIDATES]:
        (co, to), (cs, ts) = shared[name]
        unique_s = con.execute(f'SELECT count({qi(cs)}) = count(DISTINCT {qi(cs)}) FROM {s}').fetchone()[0]
        if not unique_s:
            continue
        cast = (lambda x: x) if to == ts else (lambda x: f'CAST({x} AS VARCHAR)')
        on = f'{cast("a." + qi(co))} = {cast("b." + qi(cs))}'
        paired = con.execute(f'SELECT count(*) FROM {o} a JOIN {s} b ON {on}').fetchone()[0]
        if paired > best['aligned_rows']:
            best = {'method': 'key', 'key': co, 'aligned_rows': paired, 'join': on, 'where': None}
    if rows_o == rows_s and shared:
        agree = ' + '.join(f'CAST(NOT ({differs("a." + qi(v[0][0]), "b." + qi(v[1][0]), v[0][1], v[1][1])}) AS INT)'
                           for v in shared.values())
        need = math.ceil(len(shared) / 2)
        where = f'({agree}) >= {need}'
        paired = con.execute(f'SELECT count(*) FROM {o} a JOIN {s} b ON a.rowid = b.rowid WHERE {where}').fetchone()[0]
        if paired > best['aligned_rows'] and paired >= 0.5 * rows_o:
            best = {'method': 'rowid', 'key': None, 'aligned_rows': paired, 'join': 'a.rowid = b.rowid', 'where': where}
    return best


def table_profile(con, schema, entry_o, entry_s):
    t_o = entry_o['name']
    if entry_s is None:
        return {'table': t_o, 'present': False,
                'dropped_columns': [v[0] if v[0].lower() == c else c for c, v in entry_o['columns'].items()]}
    t_s = entry_s['name']
    # Keys are real names (see real_names); report a column by its original-file name when
    # that is the real name, else by the real name (an obfuscated original).
    label = lambda c: entry_o['columns'][c][0] if entry_o['columns'][c][0].lower() == c else c
    shared = {c: (entry_o['columns'][c], entry_s['columns'][c]) for c in entry_o['columns'] if c in entry_s['columns']}
    dropped = [label(c) for c in entry_o['columns'] if c not in entry_s['columns']]
    added = [entry_s['columns'][c][0] for c in entry_s['columns'] if c not in entry_o['columns']]
    o, s = ref('o', schema, t_o), ref('s', schema, t_s)
    counts = lambda side, cols: con.execute(
        'SELECT count(*)' + ''.join(f', count({qi(c)})' for c in cols) + f' FROM {side}').fetchone()
    stats_o = counts(o, [v[0][0] for v in shared.values()])
    stats_s = counts(s, [v[1][0] for v in shared.values()])
    rows_o, rows_s = stats_o[0], stats_s[0]
    alignment = align(con, schema, t_o, t_s, shared, rows_o, rows_s)
    paired = [None] * (3 * len(shared))
    if alignment['join'] and shared:
        parts = []
        for (co, to), (cs, ts) in shared.values():
            a, b = 'a.' + qi(co), 'b.' + qi(cs)
            parts += [f'count(*) FILTER ({a} IS NOT NULL AND {b} IS NULL)',
                      f'count(*) FILTER ({a} IS NOT NULL AND {b} IS NOT NULL AND {differs(a, b, to, ts)})',
                      f'count(*) FILTER ({a} IS NULL AND {b} IS NOT NULL)']
        where = f' WHERE {alignment["where"]}' if alignment['where'] else ''
        paired = con.execute(f'SELECT {", ".join(parts)} FROM {o} a JOIN {s} b ON {alignment["join"]}{where}').fetchone()
    columns = {}
    for i, (name, ((co, _), _)) in enumerate(zip(shared, shared.values())):
        nulls_o, nulls_s = rows_o - stats_o[i + 1], rows_s - stats_s[i + 1]
        added_n, changed, removed = paired[3 * i: 3 * i + 3]
        record = {'nulls_original': nulls_o, 'nulls_sparse': nulls_s,
                  'nulls_added': added_n, 'values_changed': changed, 'nulls_removed': removed}
        record['damaged'] = bool(nulls_s > nulls_o or added_n or changed)
        columns[label(name)] = record
    alignment.pop('join'), alignment.pop('where')
    return {'table': t_o, 'present': True, 'rows_original': rows_o, 'rows_sparse': rows_s,
            'rows_lost': max(0, rows_o - rows_s), 'rows_gained': max(0, rows_s - rows_o),
            'alignment': alignment, 'dropped_columns': dropped, 'added_columns': added,
            'damaged_columns': {c: r for c, r in columns.items() if r['damaged']},
            'columns_checked': len(columns)}


def orphans(con, side, schema, a, b):
    """Rows of a[0] whose non-NULL a[1] has no partner in b[0].b[1]."""
    return con.execute(f'SELECT count(*) FROM {ref(side, schema, a[0])} x WHERE x.{qi(a[1])} IS NOT NULL AND NOT EXISTS '
                       f'(SELECT 1 FROM {ref(side, schema, b[0])} y WHERE y.{qi(b[1])} = x.{qi(a[1])})').fetchone()[0]


def profile(original, sparse, schemas, joins=(), reference=None, column_map=None):
    """schemas: {db_id: duckdb_schema}; joins: {(db_id, ((t1, c1), (t2, c2)))} with lowercase real names.
    reference: {db_id: schema_columns()} of a file with real names (default: the original);
    column_map: {db_id: labels.py mapping} (default: real name, else col_NNN by position)."""
    con = attach(original, sparse)
    try:
        out = {'databases': {}, 'joins': []}
        names = {}
        for db, schema in sorted(schemas.items()):
            tables_o = schema_columns(con, schema, catalog='o')
            ref = (reference or {}).get(db) or tables_o
            mapping = (column_map or {}).get(db)
            tables_o = real_names(tables_o, ref, mapping)[0]
            tables_s = real_names(schema_columns(con, schema, catalog='s'), ref, mapping)[0]
            names[db] = (tables_o, tables_s)
            out['databases'][db] = {
                'schema': schema,
                'dropped_tables': [e['name'] for t, e in tables_o.items() if t not in tables_s],
                'added_tables': [e['name'] for t, e in tables_s.items() if t not in tables_o],
                'tables': [table_profile(con, schema, e, tables_s.get(t)) for t, e in sorted(tables_o.items())]}
        for db, (a, b) in sorted(joins):
            tables_o, tables_s = names.get(db, ({}, {}))
            def real(side_tables, end):
                entry = side_tables.get(end[0])
                return (entry['name'], entry['columns'][end[1]][0]) if entry and end[1] in entry['columns'] else None
            ao, bo, as_, bs = real(tables_o, a), real(tables_o, b), real(tables_s, a), real(tables_s, b)
            record = {'db_id': db, 'pair': [list(a), list(b)]}
            if None in (ao, bo):
                continue
            if None in (as_, bs):
                record.update(missing_in_sparse=True, damaged=True)
            else:
                schema = schemas[db]
                record['orphans_original'] = [orphans(con, 'o', schema, ao, bo), orphans(con, 'o', schema, bo, ao)]
                record['orphans_sparse'] = [orphans(con, 's', schema, as_, bs), orphans(con, 's', schema, bs, as_)]
                record['damaged'] = any(x > y for x, y in zip(record['orphans_sparse'], record['orphans_original']))
            out['joins'].append(record)
        return out
    finally:
        con.close()


class Damage:
    """Lookups over one or more profiles (union across sparse copies), lowercase keys."""

    def __init__(self, profiles):
        self.columns, self.dropped, self.reduced, self.enlarged, self.joins = set(), set(), set(), set(), set()
        self.dropped_tables = set()
        self.kinds = {}   # (db, table, column) -> {'nulls', 'values'}
        for p in profiles:
            for db, info in p['databases'].items():
                self.dropped_tables |= {(db, t.lower()) for t in info['dropped_tables']}
                for t in info['tables']:
                    table = t['table'].lower()
                    if not t['present']:
                        self.dropped_tables.add((db, table))
                        continue
                    for c in t['dropped_columns']:
                        self.dropped.add((db, table, c.lower()))
                    for c, r in t['damaged_columns'].items():
                        key = (db, table, c.lower())
                        self.columns.add(key)
                        kinds = self.kinds.setdefault(key, set())
                        if r['nulls_added'] or r['nulls_sparse'] > r['nulls_original']:
                            kinds.add('nulls')
                        if r['values_changed']:
                            kinds.add('values')
                    if t['rows_lost']:
                        self.reduced.add((db, table))
                    if t['rows_gained']:
                        self.enlarged.add((db, table))
            for j in p['joins']:
                if j.get('damaged'):
                    self.joins.add((j['db_id'], tuple(tuple(e) for e in j['pair'])))

    def column(self, db, table, column):
        key = (db, table, column)
        return key in self.columns or key in self.dropped or (db, table) in self.dropped_tables

    def kind(self, db, table, column):
        """'dropped', 'nulls' (gained NULLs), 'values' (values changed only), or None."""
        if (db, table, column) in self.dropped or (db, table) in self.dropped_tables:
            return 'dropped'
        kinds = self.kinds.get((db, table, column), set())
        return 'nulls' if 'nulls' in kinds else 'values' if kinds else None

    def join(self, db, a, b):
        return (db, tuple(sorted((a, b)))) in self.joins


def summary(profile_):
    rows = []
    for db, info in profile_['databases'].items():
        for t in info['tables']:
            if not t['present'] or t['dropped_columns'] or t['damaged_columns'] or t['rows_lost'] or t['rows_gained']:
                rows.append({'db_id': db, 'table': t['table'], 'present': t['present'],
                             'rows_lost': t.get('rows_lost'), 'rows_gained': t.get('rows_gained'),
                             'alignment': (t.get('alignment') or {}).get('method'),
                             'dropped_columns': t['dropped_columns'],
                             'damaged_columns': {c: {k: r[k] for k in ('nulls_added', 'values_changed')}
                                                 for c, r in t.get('damaged_columns', {}).items()}})
    return rows
