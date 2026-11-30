"""Re-check original gold SQL on sparse copies whose sparsification is unknown (no LLM).

Inputs are only: the original database, one or more sparse copies of it, and the
original gold NL/SQL (JSONL from export_gold.py). How the copies were made is never
read. What changed is measured by damage_profile.py (dropped tables/columns, added
NULLs, changed values, lost/gained rows, new join orphans).

Every gold query runs on the original (R_o) and on each sparse copy (R_s), and gets
one bucket per copy:

  invariant         runs and R_s == R_o (row order compared only under a stable top-level ORDER BY)
  changed_valid     runs, R_s differs, and no NULL/damage-sensitive pattern touches a damaged column
  ambiguous         runs, R_s differs, and such a pattern touches a damaged column or table
  degenerate        R_s is empty, all NULL, or a scalar 0
  broken            reads a dropped table/column (reason recorded), errors, times out or hits the row limit
  broken_on_clean   already fails on the original
  nondeterministic  two runs on the original return different rows
  unparseable       cannot be parsed or resolved against the original schema

Patterns (sqlglot AST, resolved to base columns through aliases/CTEs):
  inner_join_on_damaged   inner/implicit join on a damaged column, or on a join whose orphans grew
  outer_join_on_damaged   outer join on a damaged column
  join_on_reduced_table   a join reading a table that lost rows
  not_in_on_damaged       NOT IN (subquery) over a damaged column
  aggregate_over_damaged  COUNT(col)/AVG/SUM/MIN/MAX over a damaged column
  count_with_damaged_join COUNT(*) in a scope that inner-joins on a damaged column
  group_by_damaged        GROUP BY a damaged column
  order_limit_on_damaged  ORDER BY a damaged column with LIMIT
  null_test_on_damaged    IS [NOT] NULL on a damaged column
  filter_on_damaged       other predicates on a damaged column (informational only)

Ambiguous items get a rule-based rewrite: the question gains a sentence stating the
NULL handling, and the SQL gains IS NOT NULL guards for NOT IN subqueries, GROUP BY
and ORDER BY ... LIMIT. A rewrite is kept only if it is admissible on every copy.
Rewrites go to rewritten.jsonl and review.jsonl only; they enter benchmark.jsonl
only with --include-rewritten (the added sentence names key columns, which makes
retrieval easier and changes the original question).

benchmark.jsonl admits an item only if every copy buckets it invariant or
changed_valid (--partly-degenerate also admits items empty on some copies but
informative on one), with one expected result per copy: count a prediction correct
only when it matches all of them.

Outputs in --out: damage.json, items.jsonl, rewritten.jsonl, benchmark.jsonl, review.jsonl, manifest.json.
"""
import argparse
import hashlib
import json
import random
import re
from collections import Counter, defaultdict
from contextlib import ExitStack
from pathlib import Path

import duckdb
import sqlglot
from sqlglot import exp
from sqlglot.optimizer.scope import traverse_scope

import damage_profile
from sql_results import (Names, base_columns, execute, lineage, load_column_map, ordered, prepare, same,
                         schema_columns)

FORMAT = 'sparse_rebucketed_gold_v2'
ADMISSIBLE = ('invariant', 'changed_valid')
REVIEW_FLAGS = ('inner_join_on_damaged', 'outer_join_on_damaged', 'join_on_reduced_table', 'not_in_on_damaged',
                'aggregate_over_damaged', 'count_with_damaged_join', 'group_by_damaged', 'order_limit_on_damaged',
                'null_test_on_damaged')


def sha256(path):
    digest = hashlib.sha256()
    with open(path, 'rb') as stream:
        for block in iter(lambda: stream.read(1 << 20), b''):
            digest.update(block)
    return digest.hexdigest()


def read_jsonl(path):
    with open(path) as stream:
        return [json.loads(line) for line in stream if line.strip()]


def write_jsonl(path, rows):
    with open(path, 'w') as stream:
        for row in rows:
            stream.write(json.dumps(row, ensure_ascii=False, sort_keys=True) + '\n')


# ---------------------------------------------------------------- buckets

def run(con, sql, timeout, max_rows):
    return execute(con, sql, timeout, max_rows)


def bucket(r_o, r_s, by_order, flags, nondeterministic=False):
    if r_o['status'] != 'ok':
        return 'broken_on_clean'
    if nondeterministic:
        return 'nondeterministic'
    if r_s['status'] != 'ok':
        return 'broken'
    sensitive = bool(set(flags) & set(REVIEW_FLAGS))
    if degenerate(r_s):
        # Emptied by the damage through a NULL-sensitive pattern (e.g. NOT IN over a
        # NULL): a question of meaning, so review and rewrite it rather than drop it.
        return 'ambiguous' if sensitive and not degenerate(r_o) else 'degenerate'
    if same(r_o, r_s, by_order):
        return 'invariant'
    return 'ambiguous' if sensitive else 'changed_valid'


def degenerate(result):
    return result['empty_result'] or result['all_null'] or result['scalar_zero']


def admitted(buckets, partly_degenerate=False):
    if partly_degenerate:
        return all(b in ADMISSIBLE + ('degenerate',) for b in buckets) and any(b in ADMISSIBLE for b in buckets)
    return all(b in ADMISSIBLE for b in buckets)


def subset(buckets):
    return 'invariant' if all(b == 'invariant' for b in buckets) else 'changed_valid'


def compact(result):
    keep = ('status', 'row_count', 'multiset_sha256', 'ordered_sha256', 'sample_rows', 'empty_result',
            'all_null', 'scalar_zero', 'error', 'columns', 'reason', 'missing')
    return {k: result[k] for k in keep if k in result}


# ---------------------------------------------------------------- AST patterns

def analyze(tree, db, damage):
    """Return ({flag: [[table, column], ...]}, hits) where hits drive the rewrites."""
    flags = defaultdict(set)
    hits = []   # (flag, scope, node, (table, column))
    scopes = list(traverse_scope(tree))
    by_expression = {id(s.expression): s for s in scopes}

    def damaged(column, scope):
        return sorted(b for b in base_columns(column, scope) if damage.column(db, *b))

    def mark(flag, column, scope, node=None):
        for base in damaged(column, scope):
            flags[flag].add(base)
            hits.append((flag, scope, node if node is not None else column, base))

    def join_pair(eq, scope):
        if isinstance(eq, exp.EQ) and isinstance(eq.left, exp.Column) and isinstance(eq.right, exp.Column):
            return [(a, b) for a in base_columns(eq.left, scope) for b in base_columns(eq.right, scope) if a[0] != b[0]]
        return []

    for scope in scopes:
        select = scope.expression
        if not isinstance(select, exp.Select):
            continue
        physical = [s.name.lower() for s in scope.sources.values() if isinstance(s, exp.Table)]
        inner_join = False
        conditions = []   # (condition, outer)
        for join in select.args.get('joins') or []:
            conditions.append((join.args.get('on'), (join.side or '').upper() in ('LEFT', 'RIGHT', 'FULL')))
        where = select.args.get('where')
        if where is not None:
            conditions.append((where, False))
        for condition, outer in conditions:
            if condition is None:
                continue
            flag = 'outer_join_on_damaged' if outer else 'inner_join_on_damaged'
            for eq in condition.find_all(exp.EQ):
                pairs = join_pair(eq, scope)
                if not pairs:
                    continue
                orphans_grew = any(damage.join(db, a, b) for a, b in pairs)
                for column in (eq.left, eq.right):
                    for base in damaged(column, scope):
                        # Changed values that still point at real rows keep the join's
                        # meaning (the answer just reflects other data); they matter only
                        # when the join gained orphans.
                        if damage.kind(db, *base) == 'values' and not orphans_grew:
                            continue
                        flags[flag].add(base)
                        hits.append((flag, scope, eq, base))
                        inner_join |= not outer
                for a, b in pairs:
                    if damage.join(db, a, b) and not (damage.column(db, *a) or damage.column(db, *b)):
                        # Orphans grew with no column damage found. Lost rows are worded
                        # by join_on_reduced_table; otherwise flag for review, no sentence.
                        flags[flag] |= {a, b}
                        inner_join |= not outer
        if len(physical) > 1:
            for table in physical:
                if (db, table) in damage.reduced:
                    flags['join_on_reduced_table'].add((table, '*'))
                    hits.append(('join_on_reduced_table', scope, None, (table, '*')))
        for node in select.find_all(exp.Not):
            if node.parent_select is not select or not isinstance(node.this, exp.In):
                continue
            query = node.this.args.get('query')
            if query is None:
                continue
            for column in node.this.this.find_all(exp.Column):
                mark('not_in_on_damaged', column, scope, node)
            sub = query.this if isinstance(query, exp.Subquery) else query
            sub_scope = by_expression.get(id(sub))
            if sub_scope is not None and isinstance(sub, exp.Select):
                for projection in sub.selects:
                    for column in projection.find_all(exp.Column):
                        for base in damaged(column, sub_scope):
                            flags['not_in_on_damaged'].add(base)
                            hits.append(('not_in_subquery', sub_scope, column, base))
        for agg in select.find_all(exp.Count, exp.Avg, exp.Sum, exp.Min, exp.Max):
            if agg.parent_select is not select:
                continue
            columns = list(agg.find_all(exp.Column))
            for column in columns:
                mark('aggregate_over_damaged', column, scope)
            if isinstance(agg, exp.Count) and not columns and inner_join:
                flags['count_with_damaged_join'] |= flags['inner_join_on_damaged']
        if select.args.get('group') is not None:
            for column in select.args['group'].find_all(exp.Column):
                mark('group_by_damaged', column, scope)
        if select.args.get('order') is not None and select.args.get('limit') is not None:
            for column in select.args['order'].find_all(exp.Column):
                mark('order_limit_on_damaged', column, scope)
        if where is not None:
            for test in where.find_all(exp.Is):
                for column in test.this.find_all(exp.Column):
                    mark('null_test_on_damaged', column, scope)
            for pred in where.find_all(exp.EQ, exp.NEQ, exp.GT, exp.GTE, exp.LT, exp.LTE, exp.Like, exp.In):
                if join_pair(pred, scope) or pred.find_ancestor(exp.Not) is not None:
                    continue
                for column in pred.find_all(exp.Column):
                    mark('filter_on_damaged', column, scope)
    return {f: sorted([list(v) for v in values]) for f, values in flags.items() if values}, hits


# ---------------------------------------------------------------- rewrites

def humanize(name):
    words = re.sub(r'([a-z0-9])([A-Z])', r'\1 \2', name).replace('_', ' ')
    return re.sub(r'\s+', ' ', words).strip().lower()


def singular(phrase, vocab=None):
    """Singularize the last word. With a vocabulary, a short result must be a word the
    questions use ('races' -> 'race' if they say 'race'; 'trans' stays 'trans')."""
    head, _, word = phrase.rpartition(' ')
    last = word
    if last.endswith('ies') and len(last) > 4:
        last = last[:-3] + 'y'
    elif last.endswith(('ches', 'shes', 'xes', 'sses')):
        last = last[:-2]
    elif last.endswith('s') and not last.endswith(('ss', 'us', 'is')) and len(last) > 3:
        last = last[:-1]
    if vocab is not None and last != word and last not in vocab and len(last) < 5:
        last = word   # short truncations like 'tran' need evidence from the questions
    return f'{head} {last}' if head else last


def a(phrase, vocab=None):
    phrase = singular(phrase, vocab)
    vowel = phrase[:1].lower() in 'aeiou' and not phrase.lower().startswith(('uni', 'use', 'usu', 'eu', 'one'))
    return ('an ' if vowel else 'a ') + phrase


class Words:
    """Readable names: original-case schema names, split on case and underscores."""

    def __init__(self, tables, vocab=None):
        self.tables, self.vocab = tables, vocab

    def singular(self, phrase):
        return singular(phrase, self.vocab)

    def a(self, phrase):
        return a(phrase, self.vocab)

    def table(self, table):
        return humanize(self.tables.get(table, {}).get('name', table))

    def column(self, table, column):
        entry = self.tables.get(table, {}).get('columns', {})
        return humanize(entry.get(column, (column,))[0])

    def qualified(self, table, column):
        tab, col = self.table(table), self.column(table, column)
        return col if tab in col else f'{tab} {col}'


def partner(node, scope, base):
    """The table on the other side of a join equality, or None."""
    if not isinstance(node, exp.EQ):
        return None
    others = {b[0] for side in (node.left, node.right) if isinstance(side, exp.Column)
              for b in base_columns(side, scope) if b != base}
    return sorted(others)[0] if others else None


def rewrite(question_text, flags, tree, hits, words, kind=lambda table, column: 'nulls'):
    """Rule-based rewrite of an ambiguous item: (text, sql, rules), or None."""
    if 'null_test_on_damaged' in flags:
        return None
    clauses, rules, guarded = [], [], set()

    def add(clause, rule):
        if clause not in clauses:
            clauses.append(clause)
            rules.append(rule)

    joined = {base for flag, _, _, base in hits if flag == 'inner_join_on_damaged'}
    for flag, scope, node, (table, column) in hits:
        tab = words.table(table)
        if flag == 'join_on_reduced_table':
            add(f'Only include records that have a matching {words.singular(tab)} record.', 'explicit_reduced_join')
            continue
        col, full = words.column(table, column), words.qualified(table, column)
        select = scope.expression
        if flag in ('inner_join_on_damaged', 'count_with_damaged_join'):
            other = partner(node, scope, (table, column))
            if kind(table, column) == 'nulls' or other is None:
                add(f'Only include records that link to {words.a(tab)} with a recorded {col}.', 'explicit_inner_join')
            else:   # recorded but changed values (e.g. orphan keys): say "existing", not "recorded"
                add(f'Only include {words.singular(tab)} records whose {col} matches an existing '
                    f'{words.singular(words.table(other))}.', 'explicit_inner_join_existing')
        elif flag == 'aggregate_over_damaged':
            if (table, column) not in joined:
                add(f'Only use {words.singular(tab)} records with a recorded {col}.', 'explicit_aggregate_nulls')
        elif flag == 'outer_join_on_damaged':
            add(f'Keep records whose {full} is not recorded.', 'explicit_outer_join')
        elif flag in ('not_in_subquery', 'group_by_damaged', 'order_limit_on_damaged'):
            key = (id(select), node.sql())
            if key not in guarded:
                guarded.add(key)
                select.where(exp.Is(this=node.copy(), expression=exp.null()).not_(), copy=False)
            if flag == 'not_in_subquery':
                add(f'Ignore {words.singular(tab)} records with no recorded {col}.', 'not_in_ignore_nulls')
            elif flag == 'group_by_damaged':
                add(f'Exclude records with no recorded {full}.', 'group_by_drop_null_group')
            else:
                add(f'Only rank {words.singular(tab)} records with a recorded {col}.', 'order_limit_drop_nulls')
    if not clauses:
        return None
    text = question_text.rstrip()
    if not text.endswith(('.', '?', '!')):
        text += '.'
    return text + ' ' + ' '.join(clauses), tree.sql(dialect='duckdb'), sorted(set(rules))


# ---------------------------------------------------------------- driver

class Copy:
    def __init__(self, path, schemas):
        self.path = Path(path).resolve()
        self.name = self.path.parent.parent.name if self.path.parent.name == 'databases' else self.path.stem
        self.sha256 = sha256(self.path)
        self.schemas = schemas

    def open(self, stack, reference, column_map=None):
        self.con = stack.enter_context(duckdb.connect(str(self.path), read_only=True))
        # One thread: float SUM/AVG and the choice among ties under LIMIT are identical
        # across runs, so R_o/R_s differences come from the data only.
        self.con.execute('SET threads=1')
        # Real-name view: an obfuscated file (col_NNN) is looked up and queried by real names.
        self.names = Names(self.con, self.schemas, reference, column_map)
        self.tables = self.names.tables

    def sql(self, text, db):
        return self.names.sql(text, db)

    def missing(self, db, tables, columns):
        have = self.tables[db]
        out = [f'{t}' for t in sorted(tables) if t not in have]
        out += [f'{t}.{c}' for t, c in sorted(columns) if t in have and c not in have[t]['columns']]
        return out


def evaluate(sql, db, original, copies, timeout, max_rows, by_order, reads):
    """R_o twice (unstable gold -> nondeterministic; unstable order -> multiset compare), R_s per copy."""
    on_original = original.sql(sql, db)
    r_o = run(original.con, on_original, timeout, max_rows)
    again = run(original.con, on_original, timeout, max_rows)
    unstable = r_o['status'] == 'ok' and (again['status'] != 'ok' or not same(r_o, again, False))
    if by_order and r_o['status'] == 'ok' and not unstable and not same(r_o, again, True):
        by_order = False
    r_s = []
    for copy in copies:
        missing = copy.missing(db, *reads)
        r_s.append({'status': 'missing_schema', 'reason': 'dropped table or column', 'missing': missing}
                   if missing else run(copy.con, copy.sql(sql, db), timeout, max_rows))
    return r_o, r_s, by_order, unstable


def rebucket(gold, databases, original_db, sparse_dbs, out, timeout=5, max_rows=100000,
             review_sample=10, seed=0, partly_degenerate=False, reference_db=None, column_map=None,
             include_rewritten=False):
    """reference_db: a file with the real column names the gold SQL uses (default: the original);
    column_map: labels.py-format mapping.json path (default: real name, else col_NNN by position);
    include_rewritten: also admit kept rewrites (reworded questions) to benchmark.jsonl."""
    out = Path(out)
    column_map_path, column_map = column_map, load_column_map(column_map)
    if out.exists() and any(out.iterdir()):
        raise FileExistsError(f'{out} already contains results; choose another --out')
    questions = read_jsonl(gold)
    vocab = {w for q in questions for w in re.findall(r'[a-z]+', (q.get('question') or '').lower())}
    worklist = {d['db_id'].lower(): d for d in json.loads(Path(databases).read_text())}
    schemas = {db: worklist[db]['duckdb_schema'] for db in sorted({q['db_id'].lower() for q in questions}) if db in worklist}
    original = Copy(original_db, schemas)
    copies = [Copy(p, schemas) for p in sparse_dbs]
    if len({c.sha256 for c in copies} | {original.sha256}) != len(copies) + 1:
        raise ValueError('Two supplied databases are byte-identical; pass distinct copies')
    if len({c.name for c in copies}) != len(copies):   # results are keyed by copy name
        for i, c in enumerate(copies):
            c.name = f'{c.name}_{i}'

    # 1. Resolve every gold query against the reference schema (real names; no data needed yet).
    reference = Path(reference_db or original_db).resolve()
    with duckdb.connect(str(reference), read_only=True) as con:
        tables = {db: schema_columns(con, schema) for db, schema in schemas.items()}
    prepared, joins = {}, set()
    for q in questions:
        db = q['db_id'].lower()
        try:
            if db not in schemas:
                raise ValueError(f'database {db} is not in {databases}')
            tree = prepare(q['sql'], q.get('dialect'), schemas[db], tables[db])
            columns, read_tables, pairs = lineage(tree)
            prepared[q['id']] = (tree, columns, read_tables)
            joins |= {(db, p) for p in pairs}
        except (ValueError, sqlglot.errors.SqlglotError) as error:
            prepared[q['id']] = str(error)[:300]

    # 2. Damage profile of each copy against the original (data only).
    profiles = []
    for copy in copies:
        print(f'profiling {copy.name}', flush=True)
        profiles.append(damage_profile.profile(original.path, copy.path, schemas, joins, tables, column_map))
    damage = damage_profile.Damage(profiles)
    print(f'{len(damage.columns)} damaged columns, {len(damage.dropped)} dropped columns, '
          f'{len(damage.dropped_tables)} dropped tables, {len(damage.reduced)} reduced tables, '
          f'{len(damage.joins)} damaged joins', flush=True)

    # 3. Execute and bucket.
    items, rewrites, benchmark = [], [], []
    with ExitStack() as stack:
        for c in [original] + copies:
            c.open(stack, tables, column_map)
        provenance = {'original': {'path': str(original.path), 'sha256': original.sha256},
                      'copies': [{'name': c.name, 'path': str(c.path), 'sha256': c.sha256} for c in copies]}
        renamed = any(c.names.renamed_columns() for c in [original] + copies)
        if renamed:
            print('column names differ from the reference: ' + ', '.join(
                f'{c.name}: {c.names.renamed_columns()} renamed' for c in [original] + copies), flush=True)
        on_copies = lambda text, db: {c.name: c.sql(text, db) for c in copies} if renamed else None
        for index, q in enumerate(questions):
            db = q['db_id'].lower()
            base = {'query_id': q['id'], 'db_id': db, 'question': q['question'], 'original_sql': q['sql']}
            if isinstance(prepared[q['id']], str):
                items.append({**base, 'bucket': 'unparseable', 'suite_bucket': 'unparseable',
                              'buckets': {c.name: 'unparseable' for c in copies}, 'error': prepared[q['id']]})
                continue
            tree, columns, read_tables = prepared[q['id']]
            sql = tree.sql(dialect='duckdb')
            flags, _ = analyze(tree, db, damage)
            r_o, r_s, by_order, unstable = evaluate(sql, db, original, copies, timeout, max_rows, ordered(tree),
                                                    (read_tables, columns))
            buckets = [bucket(r_o, r, by_order, flags, unstable) for r in r_s]
            item = {**base, 'gold_sql': sql, 'flags': flags, 'ordered_comparison': by_order,
                    'bucket': buckets[0], 'suite_bucket': buckets[0] if len(set(buckets)) == 1 else 'unstable',
                    'buckets': {c.name: b for c, b in zip(copies, buckets)},
                    'original_result': compact(r_o),
                    'sparse_results': {c.name: compact(r) for c, r in zip(copies, r_s)}}
            items.append(item)
            if admitted(buckets, partly_degenerate):
                benchmark.append({'query_id': q['id'], 'db_id': db, 'question': q['question'], 'gold_sql': sql,
                                  'subset': subset(buckets),
                                  'how_made': 'unchanged' if subset(buckets) == 'invariant' else 're-executed',
                                  'buckets': item['buckets'], 'expected_results': item['sparse_results'],
                                  'ordered_comparison': by_order, 'flags': flags,
                                  **({'gold_sql_on_copy': on_copies(sql, db)} if renamed else {}),
                                  'provenance': {**provenance, 'original_query_id': q['id']}})
            if 'ambiguous' in buckets:
                edit = sqlglot.parse_one(sql, read='duckdb')
                made = rewrite(q['question'], flags, edit, analyze(edit, db, damage)[1], Words(tables[db], vocab),
                               lambda t, c: damage.kind(db, t, c))
                if made is not None:
                    text, new_sql, rules = made
                    w_o, w_s, w_order, w_unstable = evaluate(new_sql, db, original, copies, timeout, max_rows,
                                                             ordered(edit), (read_tables, columns))
                    w_buckets = [bucket(w_o, r, w_order, {}, w_unstable) for r in w_s]
                    kept = admitted(w_buckets, partly_degenerate)
                    rid = f'{q["id"]}:rewrite:{hashlib.sha256((text + new_sql).encode()).hexdigest()[:12]}'
                    row = {'query_id': rid, 'original_query_id': q['id'], 'db_id': db, 'question': text,
                           'original_question': q['question'], 'gold_sql': new_sql, 'original_sql': sql,
                           'sql_changed': new_sql != sql, 'rules': rules, 'flags': flags, 'kept': kept,
                           'buckets': {c.name: b for c, b in zip(copies, w_buckets)},
                           'original_result': compact(w_o),
                           'sparse_results': {c.name: compact(r) for c, r in zip(copies, w_s)}}
                    rewrites.append(row)
                    if kept and include_rewritten:
                        benchmark.append({'query_id': rid, 'db_id': db, 'question': text, 'gold_sql': new_sql,
                                          'subset': 'rewritten', 'how_made': 'rewritten', 'rules': rules,
                                          'buckets': row['buckets'], 'expected_results': row['sparse_results'],
                                          'ordered_comparison': w_order, 'flags': flags,
                                          **({'gold_sql_on_copy': on_copies(new_sql, db)} if renamed else {}),
                                          'provenance': {**provenance, 'original_query_id': q['id']}})
            if (index + 1) % 250 == 0:
                print(f'{index + 1}/{len(questions)}; {dict(Counter(i["bucket"] for i in items))}', flush=True)

    rng = random.Random(seed)
    review = [{'kind': 'ambiguous_original', 'item': i, 'annotations': []}
              for i in items if 'ambiguous' in i['buckets'].values()]
    review += [{'kind': 'rewrite', 'item': r, 'annotations': []} for r in rewrites]
    pools = defaultdict(list)
    for i in items:
        if 'ambiguous' not in i['buckets'].values():
            pools[i['suite_bucket']].append(i)
    for key in sorted(pools):
        for i in rng.sample(pools[key], min(review_sample, len(pools[key]))):
            review.append({'kind': f'sample:{key}', 'item': i, 'annotations': []})

    out.mkdir(parents=True, exist_ok=True)
    (out / 'damage.json').write_text(json.dumps(
        {c.name: p for c, p in zip(copies, profiles)}, indent=1, ensure_ascii=False) + '\n')
    write_jsonl(out / 'items.jsonl', items)
    write_jsonl(out / 'rewritten.jsonl', rewrites)
    write_jsonl(out / 'benchmark.jsonl', benchmark)
    write_jsonl(out / 'review.jsonl', review)
    report = {
        'format': FORMAT, 'gold': str(Path(gold).resolve()), 'gold_sha256': sha256(gold),
        'databases': str(Path(databases).resolve()), **provenance,
        'reference': {'path': str(reference), 'sha256': sha256(reference)},
        'column_map': str(Path(column_map_path).resolve()) if column_map_path else None,
        'renamed_columns': {c.name: c.names.renamed_columns() for c in [original] + copies},
        'damage_summary': {c.name: damage_profile.summary(p) for c, p in zip(copies, profiles)},
        'damaged_joins': sorted([[db, [list(e) for e in pair]] for db, pair in damage.joins]),
        'questions': len(items),
        'buckets_primary_copy': dict(Counter(i['bucket'] for i in items)),
        'buckets_suite': dict(Counter(i['suite_bucket'] for i in items)),
        'buckets_by_copy': {c.name: dict(Counter(i['buckets'][c.name] for i in items)) for c in copies},
        'broken_reasons': dict(Counter(r.get('reason', r.get('status')) for i in items
                                       for r in i.get('sparse_results', {}).values() if r['status'] != 'ok')),
        'flag_counts': dict(Counter(f for i in items for f in i.get('flags', {}))),
        'rewrites': {'made': len(rewrites), 'kept': sum(r['kept'] for r in rewrites),
                     'sql_changed': sum(r['sql_changed'] for r in rewrites),
                     'rules': dict(Counter(x for r in rewrites for x in r['rules']))},
        'benchmark': {'items': len(benchmark), 'by_subset': dict(Counter(b['subset'] for b in benchmark))},
        'review_items': len(review), 'review_by_kind': dict(Counter(r['kind'] for r in review)),
        'settings': {'partly_degenerate': partly_degenerate, 'include_rewritten': include_rewritten,
                     'timeout_seconds': timeout, 'max_rows': max_rows,
                     'review_sample_per_bucket': review_sample, 'seed': seed,
                     'duckdb_version': duckdb.__version__, 'sqlglot_version': sqlglot.__version__},
        'notes': [
            'No sparsification settings are read; damage is measured from the data (damage.json).',
            'R_o comes from the original; R_s from each sparse copy. Results compare as multisets, or in order only '
            'under a top-level ORDER BY that is stable on two runs of the original. NULLs compare as equal values.',
            'Score a prediction as correct only when it matches expected_results on every copy.',
            'Report the invariant, changed_valid (and, with include_rewritten, rewritten) subsets separately.',
            'Rewrites are rule-based template sentences; check them by hand. Unless include_rewritten is set '
            'they are in rewritten.jsonl only, not in benchmark.jsonl.',
        ],
    }
    (out / 'manifest.json').write_text(json.dumps(report, indent=2, ensure_ascii=False) + '\n')
    print(json.dumps({'out': str(out), 'suite': report['buckets_suite'], 'broken': report['broken_reasons'],
                      'rewrites': report['rewrites'], 'benchmark': report['benchmark']}, indent=1), flush=True)
    return report


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--gold', type=Path, required=True, help='JSONL from export_gold.py: id, db_id, question, sql, dialect')
    ap.add_argument('--databases', type=Path, required=True,
                    help='JSON list mapping db_id to duckdb_schema (e.g. out/filtered/<dataset>/databases.json)')
    ap.add_argument('--original-db', type=Path, required=True, help='original DuckDB file')
    ap.add_argument('--sparse-db', type=Path, nargs='+', required=True, help='one or more sparse DuckDB files')
    ap.add_argument('--out', type=Path, required=True)
    ap.add_argument('--timeout', type=float, default=5)
    ap.add_argument('--max-rows', type=int, default=100000)
    ap.add_argument('--review-sample', type=int, default=10)
    ap.add_argument('--seed', type=int, default=0)
    ap.add_argument('--partly-degenerate', action='store_true',
                    help='admit items degenerate on some copies but informative on at least one')
    ap.add_argument('--reference-db', type=Path,
                    help='DuckDB with the real column names the gold SQL uses, e.g. the documented file when '
                         '--original-db is obfuscated (default: --original-db)')
    ap.add_argument('--column-map', type=Path,
                    help='mapping.json {db: {"tables": {real: shown}, "columns": {table: {real: shown}}}} for files '
                         'whose names differ (default: real name, else col_NNN by reference position)')
    ap.add_argument('--include-rewritten', action='store_true',
                    help='also admit reworded ambiguous items to benchmark.jsonl (default: rewritten.jsonl only)')
    args = ap.parse_args()
    rebucket(args.gold, args.databases, args.original_db, args.sparse_db, args.out, args.timeout, args.max_rows,
             args.review_sample, args.seed, args.partly_degenerate, args.reference_db, args.column_map,
             args.include_rewritten)


if __name__ == '__main__':
    main()
