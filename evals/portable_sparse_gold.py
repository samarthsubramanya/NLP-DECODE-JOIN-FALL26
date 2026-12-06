"""SQL lineage and result fingerprints shared by the portable sparse NL gold tools."""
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


FORMAT = 'portable_sparse_nl_v1'


def sha256(path):
    digest = hashlib.sha256()
    with open(path, 'rb') as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b''):
            digest.update(block)
    return digest.hexdigest()


def jsonl(path):
    with open(path) as stream:
        return [json.loads(line) for line in stream if line.strip()]


def write_json(path, value):
    path.write_text(json.dumps(value, indent=2, ensure_ascii=False) + '\n')


def write_jsonl(path, rows):
    with path.open('w') as stream:
        for row in rows:
            stream.write(json.dumps(row, ensure_ascii=False, sort_keys=True) + '\n')


def load_questions(corpus):
    manifest = json.loads((corpus / 'manifest.json').read_text())
    if manifest.get('format') != FORMAT:
        raise ValueError('Expected a portable sparse natural-language corpus')
    if sha256(corpus / 'questions.jsonl') != manifest['questions.jsonl_sha256']:
        raise ValueError('questions.jsonl differs from its frozen manifest')
    rows = jsonl(corpus / 'questions.jsonl')
    if len(rows) != manifest['questions'] or len({r['query_id'] for r in rows}) != len(rows):
        raise ValueError('Question count or IDs differ from the frozen manifest')
    return manifest, rows


def schema_columns(con, schema):
    out = {}
    for table, col, dtype, pos in con.execute(
        'SELECT table_name, column_name, data_type, ordinal_position FROM information_schema.columns '
        'WHERE table_schema = ? ORDER BY table_name, ordinal_position', [schema]
    ).fetchall():
        out.setdefault(table.lower(), {})[col.lower()] = {
            'table': table, 'column': col, 'type': dtype, 'position': pos,
        }
    return out


def source_of(scope, alias):
    while scope is not None:
        if alias in scope.sources:
            return scope.sources[alias]
        scope = scope.parent
    return None


def base_columns(column, scope, seen=None):
    """Follow a qualified reference through CTE/derived-table passthrough outputs."""
    seen = set() if seen is None else seen
    key = (id(scope), column.table, column.name)
    if key in seen:
        return set(), False
    seen = seen | {key}
    source = source_of(scope, column.table)
    if isinstance(source, exp.Table):
        return {(source.name.lower(), column.name.lower())}, True
    if not isinstance(source, Scope):
        return set(), False
    matches = [v for v in source.expression.selects if v.alias_or_name.lower() == column.name.lower()]
    if len(matches) != 1:
        return set(), False
    value = matches[0]
    value = value.this if isinstance(value, exp.Alias) else value
    if isinstance(value, exp.Column):
        return base_columns(value, source, seen)
    found = set()
    for child in value.find_all(exp.Column):
        found.update(base_columns(child, source, seen)[0])
    return found, False


def prepare_sql(sql, dialect, columns, schema):
    """Qualify one SELECT against its documented schema; never change join semantics."""
    trees = [tree for tree in sqlglot.parse(sql, read=dialect or None) if tree is not None]
    if len(trees) != 1 or not isinstance(trees[0], exp.Query):
        raise ValueError('Expected exactly one read-only query')
    tree = trees[0]
    # SQLite's double-quoted-string fallback applies only to unknown, unqualified names.
    # Do this before normalizing identifiers so string literal case is preserved.
    if dialect == 'sqlite':
        known = {c for cols in columns.values() for c in cols}
        known.update(v.alias_or_name.lower() for v in tree.find_all(exp.Alias))
        for col in list(tree.find_all(exp.Column)):
            if not col.table and col.this.args.get('quoted') and col.name.lower() not in known:
                col.replace(exp.Literal.string(col.name))
    for ident in tree.find_all(exp.Identifier):
        ident.set('this', ident.name.lower())
    physical = {id(src): src for scope in traverse_scope(tree) for src in scope.sources.values()
                if isinstance(src, exp.Table)}
    for table in physical.values():
        if table.name not in columns:
            raise ValueError(f'Unknown table: {table.name}')
        table.set('db', None)
        table.set('catalog', None)
    tree = qualify(tree, dialect='duckdb',
                   schema={t: {c: v['type'] for c, v in cols.items()} for t, cols in columns.items()},
                   expand_stars=True, validate_qualify_columns=True, quote_identifiers=True)
    return tree


def render_question(tree, columns, schema, db_id, obfuscated=False):
    """Map physical columns only; derived output aliases remain stable across renaming."""
    tree = tree.copy()
    scopes = list(traverse_scope(tree))
    physical = {id(src): src for scope in scopes for src in scope.sources.values() if isinstance(src, exp.Table)}
    tables = sorted({src.name.lower() for src in physical.values()})
    referenced, pairs, issues = set(), set(), set()
    mutations = {}
    for scope in scopes:
        for col in scope.columns:
            found, _ = base_columns(col, scope)
            referenced.update(found)
            src = source_of(scope, col.table)
            if isinstance(src, exp.Table):
                mutations[id(col)] = (col, src.name.lower(), col.name.lower())
        for node in scope.expression.find_all(exp.Predicate):
            if node.find_ancestor(exp.Select) is not scope.expression:
                continue
            if not node.find_ancestor(exp.Join, exp.Where, exp.Having):
                continue
            ends = set()
            for col in node.find_all(exp.Column):
                ends.update(base_columns(col, scope)[0])
            if len({t for t, c in ends}) < 2:
                continue
            if not isinstance(node, exp.EQ) or not isinstance(node.left, exp.Column) or not isinstance(node.right, exp.Column):
                issues.add('non_equality_or_computed_join')
                continue
            left, ld = base_columns(node.left, scope)
            right, rd = base_columns(node.right, scope)
            if not ld or not rd or len(left) != 1 or len(right) != 1:
                issues.add('ambiguous_or_computed_lineage')
                continue
            a, b = next(iter(left)), next(iter(right))
            if a[0] == b[0]:
                issues.add('self_join')
                continue
            if node.find_ancestor(exp.Or):
                issues.add('alternative_join_predicates')
            pairs.add(tuple(sorted((a, b))))
    if len(physical) != len(tables):
        # Repeated references can also be independent subqueries; flag conservatively.
        issues.add('repeated_table_references')
    covered = {t for pair in pairs for t, c in pair}
    if len(tables) > 1 and covered != set(tables):
        issues.add('not_all_tables_have_equality_join_labels')
    if any(join.method == 'NATURAL' for join in tree.find_all(exp.Join)):
        issues.add('natural_join')

    def name(table, column):
        record = columns[table][column]
        return f"col_{record['position']:03d}" if obfuscated else record['column']

    for col, table, column in mutations.values():
        col.set('this', exp.to_identifier(name(table, column), quoted=True))
    for table in physical.values():
        table.set('this', exp.to_identifier(next(iter(columns[table.name.lower()].values()))['table'], quoted=True))
        table.set('db', exp.to_identifier(schema, quoted=True))
    canonical = lambda t: next(iter(columns[t].values()))['table']
    labels = [{'source': [canonical(a[0]), name(*a)], 'target': [canonical(b[0]), name(*b)]}
              for a, b in sorted(pairs)]
    return {
        'gold_sql': tree.sql(dialect='duckdb'), 'dialect': 'duckdb',
        'gold_tables': [f'{db_id}.{canonical(t)}' for t in tables],
        'gold_columns': [f'{db_id}.{canonical(t)}.{name(t,c)}' for t,c in sorted(referenced)],
        'column_references': [[canonical(t), name(t,c)] for t,c in sorted(referenced)],
        'gold_joins': labels, 'joins_evaluable': not issues and bool(labels),
        'join_label_issues': sorted(issues),
    }


def typed(value):
    """Lossless, deterministic JSON values for reference-result fingerprints."""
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
        return {str(k): typed(v) for k,v in sorted(value.items(), key=lambda x: str(x[0]))}
    return {type(value).__name__: str(value)}


def execute_reference(con, sql, timeout=5, max_rows=100000):
    """Bound time/size, keep duplicate rows, and never label errors as empty answers."""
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
        hashes, sample, ordered = [], [], hashlib.sha256()
        while True:
            batch = cur.fetchmany(1024)
            if not batch:
                break
            for row in batch:
                values = typed(row)
                payload = json.dumps(values, sort_keys=True, ensure_ascii=False, separators=(',', ':')).encode()
                digest = hashlib.sha256(payload).digest()
                hashes.append(digest)
                ordered.update(digest)
                if len(sample) < 3:
                    sample.append(values)
                if len(hashes) > max_rows:
                    return {'status': 'row_limit_exceeded', 'max_rows': max_rows}
        return {'status': 'ok', 'row_count': len(hashes), 'columns': columns,
                'multiset_sha256': hashlib.sha256(b''.join(sorted(hashes))).hexdigest(),
                'ordered_sha256': ordered.hexdigest(), 'sample_rows': sample,
                'empty_result': len(hashes) == 0,
                'scalar_zero': len(hashes) == 1 and len(sample[0]) == 1 and sample[0][0] == 0}
    except duckdb.Error as error:
        return {'status': 'timeout' if timed_out.is_set() else 'error', 'error': str(error)[:1500]}
    finally:
        timer.cancel()
        timer.join()


def affected(question, mode, source_columns=(), target_columns=(), tables=(), known=True, rate=None):
    if mode == 'clean' or (rate == 0 and mode in ('pk_null', 'fk_null')) or (rate == 1 and mode == 'row_sample'):
        return {'potentially_affected': False, 'columns': [], 'tables': [], 'reason': 'no perturbation'}
    if not known:
        return {'potentially_affected': None, 'columns': [], 'tables': [], 'reason': 'perturbation mask unknown'}
    if mode == 'row_sample':
        selected = {t.lower() for t in tables}
        touched = sorted(t for t in question['gold_tables'] if t.lower() in selected)
        return {'potentially_affected': bool(touched), 'columns': [], 'tables': touched, 'reason': 'row sampling'}
    if mode not in ('pk_null', 'fk_null'):
        return {'potentially_affected': None, 'columns': [], 'tables': [], 'reason': 'unknown perturbation mode'}
    changed = target_columns if mode == 'pk_null' else source_columns
    normalize = lambda rows: {tuple(v.lower() for v in row) for row in rows}
    overlap = sorted(normalize(question['column_references']) & normalize(changed))
    return {'potentially_affected': bool(overlap), 'columns': [list(v) for v in overlap],
            'tables': [], 'reason': 'SQL column lineage intersects selected perturbation columns'}
