"""SQL preparation, column lineage and exact result fingerprints for sparse gold re-checks."""
import datetime
import decimal
import hashlib
import json
import math
import threading

import duckdb
import sqlglot
from sqlglot import exp
from sqlglot.optimizer.qualify import qualify
from sqlglot.optimizer.scope import Scope, traverse_scope


def qi(name):
    return '"' + str(name).replace('"', '""') + '"'


def schema_columns(con, schema, catalog=None):
    """{table_lower: {'name': table, 'columns': {column_lower: (column, type)}}} for one schema."""
    where = 'table_schema = ?' + (' AND table_catalog = ?' if catalog else '')
    out = {}
    for table, column, dtype in con.execute(
            'SELECT table_name, column_name, data_type FROM information_schema.columns '
            f'WHERE {where} ORDER BY table_name, ordinal_position', [schema] + ([catalog] if catalog else [])).fetchall():
        entry = out.setdefault(table.lower(), {'name': table, 'columns': {}})
        entry['columns'][column.lower()] = (column, dtype)
    return out


# ---------------------------------------------------------------- column names that differ per file
#
# Gold SQL uses the real names of a reference database (documented or stripped). An
# obfuscated file renames columns to col_NNN by their position in the documented file
# (the convention of evals/labels.py; table names are kept). Each file's schema is
# re-keyed by real names, and SQL written with real names is translated before it runs.

def real_names(file_tables, ref_tables, mapping=None):
    """(tables, renames) for one database of one file.

    tables   schema_columns() shape keyed by the reference's real (lowercase) names, with the
             file's own names as values, so callers look up by real name and query by file name
    renames  {real_table: {'table': file_table, 'columns': {real_column: file_column}}} for what differs

    Per column: the real name when the file has it; else, with `mapping` (labels.py format
    {"tables": {real: shown}, "columns": {real_table: {real: shown}}}), the mapped name; else
    col_NNN from the column's position in the reference. Unmatched file columns keep their names.
    """
    tables, renames, used = {}, {}, set()
    table_map = {k.lower(): v.lower() for k, v in (mapping or {}).get('tables', {}).items()}
    column_maps = {k.lower(): {c.lower(): v.lower() for c, v in m.items()}
                   for k, m in (mapping or {}).get('columns', {}).items()}
    for t, ref in ref_tables.items():
        entry = file_tables.get(table_map.get(t, t))
        if entry is None:
            continue
        used.add(table_map.get(t, t))
        cmap = column_maps.get(t, {})
        columns, taken = {}, set()
        for position, c in enumerate(ref['columns'], 1):
            for name in ((cmap[c],) if c in cmap else (c, f'col_{position:03d}')):
                if name in entry['columns'] and name not in taken:
                    columns[c] = entry['columns'][name]
                    taken.add(name)
                    break
        for c, value in entry['columns'].items():
            if c not in taken and c not in columns:
                columns[c] = value
        tables[t] = {'name': entry['name'], 'columns': columns}
        changed = {c: v[0] for c, v in columns.items() if v[0].lower() != c}
        if changed or entry['name'].lower() != t:
            renames[t] = {'table': entry['name'], 'columns': changed}
    for t, entry in file_tables.items():
        if t not in used and t not in tables:
            tables[t] = entry
    return tables, renames


def translate(sql, renames):
    """SQL with real names (as prepare() writes it) -> the same query in one file's names."""
    if not renames:
        return sql
    tree = sqlglot.parse_one(sql, read='duckdb')
    for scope in traverse_scope(tree):
        for column in scope.columns:
            s, source = scope, None
            if not column.table:   # unqualified: only safe with a single table in scope
                tables_ = [v for v in scope.sources.values() if isinstance(v, exp.Table)]
                source = tables_[0] if len(scope.sources) == 1 and len(tables_) == 1 else None
            while column.table and s is not None and source is None:   # correlated subqueries read outer sources
                source = s.sources.get(column.table)
                s = s.parent
            if isinstance(source, exp.Table):
                new = renames.get(source.name.lower(), {}).get('columns', {}).get(column.name.lower())
                if new:
                    column.set('this', exp.to_identifier(new, quoted=True))
    for table in tree.find_all(exp.Table):
        r = renames.get(table.name.lower())
        if r and table.args.get('db') is not None and r['table'] != table.name:
            alias = table.alias_or_name
            table.set('this', exp.to_identifier(r['table'], quoted=True))
            if not table.alias:
                table.set('alias', exp.TableAlias(this=exp.to_identifier(alias, quoted=True)))
    return tree.sql(dialect='duckdb')


def load_column_map(path):
    """--column-map: a labels.py-format mapping.json ({db: {"tables", "columns"}}), or None for automatic."""
    if not path:
        return {}
    return {k.lower(): v for k, v in json.loads(open(path).read()).items()}


class Names:
    """Real-name view of one DuckDB file: .tables[db], .renames[db], .sql(text, db)."""

    def __init__(self, con, schemas, reference, column_map=None):
        self.tables, self.renames = {}, {}
        for db, schema in schemas.items():
            self.tables[db], self.renames[db] = real_names(schema_columns(con, schema), reference.get(db, {}),
                                                           (column_map or {}).get(db))

    def sql(self, text, db):
        return translate(text, self.renames.get(db))

    def renamed_columns(self):
        return sum(len(r['columns']) for db in self.renames.values() for r in db.values())


# ---------------------------------------------------------------- SQL preparation and lineage

def prepare(sql, dialect, schema, tables):
    """Parse one read-only query, qualify every column against `tables` (from schema_columns)
    and point physical tables at `schema`. Raises ValueError when it cannot be resolved."""
    trees = [t for t in sqlglot.parse(sql, read=dialect or None) if t is not None]
    if len(trees) != 1 or not isinstance(trees[0], exp.Query):
        raise ValueError('expected exactly one read-only query')
    tree = trees[0]
    known = {c for t in tables.values() for c in t['columns']}
    if dialect == 'sqlite':   # SQLite reads an unknown double-quoted name as a string
        known_or_alias = known | {a.alias_or_name.lower() for a in tree.find_all(exp.Alias)}
        for col in list(tree.find_all(exp.Column)):
            if not col.table and col.this.args.get('quoted') and col.name.lower() not in known_or_alias:
                col.replace(exp.Literal.string(col.name))
    for ident in tree.find_all(exp.Identifier):
        ident.set('this', ident.name.lower())
    for scope in traverse_scope(tree):
        for source in scope.sources.values():
            if isinstance(source, exp.Table):
                if source.name not in tables:
                    raise ValueError(f'unknown table: {source.name}')
                source.set('db', None)
                source.set('catalog', None)
    try:
        tree = qualify(tree, dialect='duckdb',
                       schema={t: {c: v[1] for c, v in e['columns'].items()} for t, e in tables.items()},
                       expand_stars=True, validate_qualify_columns=True, quote_identifiers=True)
    except Exception as error:   # sqlglot raises several error types here
        raise ValueError(f'cannot qualify: {error}') from error
    for scope in traverse_scope(tree):
        for source in scope.sources.values():
            if isinstance(source, exp.Table):
                source.set('db', exp.to_identifier(schema, quoted=True))
    return tree


def source_of(scope, alias):
    while scope is not None:
        if alias in scope.sources:
            return scope.sources[alias]
        scope = scope.parent
    return None


def base_columns(column, scope, seen=None):
    """Base (table, column) pairs behind a qualified column, through CTEs and derived tables."""
    seen = set() if seen is None else seen
    key = (id(scope), column.table, column.name)
    if key in seen:
        return set()
    seen = seen | {key}
    source = source_of(scope, column.table)
    if isinstance(source, exp.Table):
        return {(source.name.lower(), column.name.lower())}
    if not isinstance(source, Scope):
        return set()
    matches = [v for v in source.expression.selects if v.alias_or_name.lower() == column.name.lower()]
    if len(matches) != 1:
        return set()
    value = matches[0].this if isinstance(matches[0], exp.Alias) else matches[0]
    found = set()
    for child in ([value] if isinstance(value, exp.Column) else value.find_all(exp.Column)):
        found |= base_columns(child, source, seen)
    return found


def lineage(tree):
    """All base columns a query reads, its physical tables, and its column-equality joins."""
    columns, tables, joins = set(), set(), set()
    for scope in traverse_scope(tree):
        for source in scope.sources.values():
            if isinstance(source, exp.Table):
                tables.add(source.name.lower())
        for column in scope.columns:
            columns |= base_columns(column, scope)
        for eq in scope.expression.find_all(exp.EQ):
            if isinstance(eq.left, exp.Column) and isinstance(eq.right, exp.Column):
                left, right = base_columns(eq.left, scope), base_columns(eq.right, scope)
                for a in left:
                    for b in right:
                        if a[0] != b[0]:
                            joins.add(tuple(sorted((a, b))))
    return columns, tables, joins


def ordered(tree):
    return isinstance(tree, exp.Query) and tree.args.get('order') is not None


# ---------------------------------------------------------------- execution

def typed(value):
    """Lossless, deterministic JSON values for result fingerprints (None stays None)."""
    if value is None or isinstance(value, (str, bool, int)):
        return value
    if isinstance(value, float):
        return {'float': repr(value) if math.isfinite(value) else str(value)}
    if isinstance(value, decimal.Decimal):
        return {'decimal': str(value)}
    if isinstance(value, (datetime.date, datetime.time, datetime.datetime, datetime.timedelta)):
        return {type(value).__name__: str(value)}
    if isinstance(value, bytes):
        return {'bytes': value.hex()}
    if isinstance(value, (list, tuple)):
        return [typed(v) for v in value]
    if isinstance(value, dict):
        return {str(k): typed(v) for k, v in sorted(value.items(), key=lambda x: str(x[0]))}
    return {type(value).__name__: str(value)}


ZEROS = (0, {'float': '0.0'}, {'decimal': '0'})


def execute(con, sql, timeout=5, max_rows=100000):
    """Run with a time and size bound. Keeps duplicates; errors are never empty answers."""
    timed_out = threading.Event()

    def interrupt():
        timed_out.set()
        con.interrupt()

    timer = threading.Timer(timeout, interrupt)
    timer.daemon = True
    timer.start()
    try:
        cur = con.execute(sql)
        columns = [{'name': c[0], 'type': str(c[1])} for c in cur.description]
        hashes, sample, order, nulls = [], [], hashlib.sha256(), 0
        while True:
            batch = cur.fetchmany(1024)
            if not batch:
                break
            for row in batch:
                values = typed(row)
                nulls += all(v is None for v in values)
                digest = hashlib.sha256(json.dumps(values, sort_keys=True, ensure_ascii=False,
                                                   separators=(',', ':')).encode()).digest()
                hashes.append(digest)
                order.update(digest)
                if len(sample) < 3:
                    sample.append(values)
                if len(hashes) > max_rows:
                    return {'status': 'row_limit_exceeded', 'max_rows': max_rows}
        n = len(hashes)
        return {'status': 'ok', 'row_count': n, 'columns': columns,
                'multiset_sha256': hashlib.sha256(b''.join(sorted(hashes))).hexdigest(),
                'ordered_sha256': order.hexdigest(), 'sample_rows': sample,
                'empty_result': n == 0, 'all_null': n > 0 and nulls == n,
                'scalar_zero': n == 1 and len(sample[0]) == 1 and sample[0][0] in ZEROS}
    except duckdb.Error as error:
        return {'status': 'timeout' if timed_out.is_set() else 'error', 'error': str(error)[:1500]}
    finally:
        timer.cancel()
        timer.join()


def same(a, b, by_order):
    key = 'ordered_sha256' if by_order else 'multiset_sha256'
    return a['row_count'] == b['row_count'] and a[key] == b[key]
