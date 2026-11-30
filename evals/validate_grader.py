"""Check 1: does the new sparse gold grade predictions more accurately than the original gold?

Takes one rebucket_sparse_gold.py output and builds predictions whose correctness is
known without asking any grader:

  correct   meaning-preserving rewrites of the gold SQL (alias rename, reversed AND
            conjuncts, swapped = operands); kept only if they match the gold on the original
  wrong     mutations of the gold SQL, kept only if their result differs from the gold
            on the ORIGINAL database, which proves them wrong regardless of sparsity

Mutation types are fixed in advance and do not reuse the flagger's AST rules:
  drop_join_condition, inner_to_left, drop_where, negate_comparison, literal_nonexistent,
  literal_other_value, aggregate_swap, count_distinct_toggle, swap_select_column,
  distinct_toggle, order_flip

Every prediction runs on the original and on each sparse copy, then is graded by:

  A   original questions, expected answer R_o (the original database)
  B   original questions, expected answer R_s on the first copy, no filtering
  C1  new gold with the first copy only: admitted items (+ kept rewrites if the run
      was made with --include-rewritten)
  C3  new gold with every copy: benchmark.jsonl, must match every copy

A verdict is wrong when a correct prediction is judged wrong (false negative) or a
wrong prediction is judged correct (false positive). C grades fewer items, so the
report gives coverage and also compares A/B/C on exactly the items C grades.

    python evals/validate_grader.py --run out/sparse_gold/bird/pk_null_0.1
"""
import argparse
import json
import random
from collections import Counter, defaultdict
from contextlib import ExitStack
from pathlib import Path

import duckdb
import sqlglot
from sqlglot import exp
from sqlglot.optimizer.scope import traverse_scope

from sql_results import Names, base_columns, execute, load_column_map, ordered, qi, same, schema_columns

ADMISSIBLE = ('invariant', 'changed_valid')
PROTOCOLS = ('A', 'B', 'C1', 'C3')
FLIP = {exp.EQ: exp.NEQ, exp.NEQ: exp.EQ, exp.GT: exp.LTE, exp.GTE: exp.LT, exp.LT: exp.GTE, exp.LTE: exp.GT}
AGG = {exp.Avg: exp.Sum, exp.Sum: exp.Avg, exp.Max: exp.Min, exp.Min: exp.Max}


def read_jsonl(path):
    with open(path) as stream:
        return [json.loads(line) for line in stream if line.strip()]


# ---------------------------------------------------------------- predictions

def top(tree):
    return tree if isinstance(tree, exp.Select) else None


def comparisons(select):
    """Column-vs-literal comparisons in the top-level WHERE."""
    where = select.args.get('where') if select else None
    if where is None:
        return []
    out = []
    for node in where.find_all(*FLIP):
        if node.parent_select is not select:
            continue
        sides = (node.left, node.right)
        if any(isinstance(s, exp.Column) for s in sides) and any(isinstance(s, exp.Literal) for s in sides):
            out.append(node)
    return out


def equivalents(sql):
    out = []
    tree = sqlglot.parse_one(sql, read='duckdb')
    aliases = [t.alias for t in tree.find_all(exp.Table) if t.alias]
    if aliases and len(aliases) == len(set(aliases)):
        t = tree.copy()
        rename = {a: f'r_{a}' for a in aliases}
        for table in t.find_all(exp.Table):
            if table.alias in rename:
                table.set('alias', exp.TableAlias(this=exp.to_identifier(rename[table.alias], quoted=True)))
        for column in t.find_all(exp.Column):
            if column.table in rename:
                column.set('table', exp.to_identifier(rename[column.table], quoted=True))
        out.append(('alias_rename', t.sql(dialect='duckdb')))
    select = top(tree)
    where = select.args.get('where') if select else None
    if where is not None and isinstance(where.this, exp.And):
        t = tree.copy()
        conjuncts = list(t.args['where'].this.flatten())
        if len(conjuncts) > 1:
            t.set('where', exp.Where(this=exp.and_(*reversed([c.copy() for c in conjuncts]))))
            out.append(('and_reorder', t.sql(dialect='duckdb')))
    t = tree.copy()
    swapped = False
    for eq in list(t.find_all(exp.EQ)):
        eq.replace(exp.EQ(this=eq.right.copy(), expression=eq.left.copy()))
        swapped = True
    if swapped:
        out.append(('eq_swap', t.sql(dialect='duckdb')))
    return out


def mutants(sql, con, tables, render=lambda text: text):
    """(type, sql) for each mutation type that applies (first site, deterministic).
    tables: schema_columns() with real names; render: real-name SQL -> SQL for `con`'s file."""
    tree = sqlglot.parse_one(sql, read='duckdb')
    out = []

    def emit(name, t):
        out.append((name, t.sql(dialect='duckdb')))

    t = tree.copy()
    join = next((j for j in t.find_all(exp.Join) if j.args.get('on') is not None and not j.side), None)
    if join is not None:
        join.set('on', exp.true())
        emit('drop_join_condition', t)
    t = tree.copy()
    join = next((j for j in t.find_all(exp.Join) if j.args.get('on') is not None and not j.side), None)
    if join is not None:
        join.set('side', 'LEFT')
        join.set('kind', None)
        emit('inner_to_left', t)
    t = tree.copy()
    if top(t) is not None and t.args.get('where') is not None:
        t.set('where', None)
        emit('drop_where', t)
    t = tree.copy()
    found = comparisons(top(t))
    if found:
        node = found[0]
        node.replace(FLIP[type(node)](this=node.left.copy(), expression=node.right.copy()))
        emit('negate_comparison', t)
    t = tree.copy()
    found = comparisons(top(t))
    if found:
        literal = next(s for s in (found[0].left, found[0].right) if isinstance(s, exp.Literal))
        if literal.is_string:
            literal.replace(exp.Literal.string(literal.this + '_zz_missing'))
        else:
            literal.replace(exp.Literal.number(float(literal.this) + 987654))
        emit('literal_nonexistent', t)
    t = tree.copy()
    scope = next((s for s in traverse_scope(t) if s.expression is top(t)), None)
    found = [n for n in comparisons(top(t)) if isinstance(n, exp.EQ)]
    if found and scope is not None:
        node = found[0]
        column = next(s for s in (node.left, node.right) if isinstance(s, exp.Column))
        literal = next(s for s in (node.left, node.right) if isinstance(s, exp.Literal))
        bases = base_columns(column, scope)
        source = scope.sources.get(column.table)
        if len(bases) == 1 and isinstance(source, exp.Table):
            schema, table, col = source.db, source.name, column.name
            try:
                value = con.execute(render(f'SELECT DISTINCT {qi(col)} FROM {qi(schema)}.{qi(table)} WHERE '
                                           f'{qi(col)} IS NOT NULL AND CAST({qi(col)} AS VARCHAR) <> ? '
                                           'ORDER BY 1 LIMIT 1'), [literal.this]).fetchone()
            except duckdb.Error:
                value = None
            if value is not None:
                v = value[0]
                literal.replace(exp.Literal.number(v) if isinstance(v, (int, float)) and not isinstance(v, bool)
                                else exp.Literal.string(str(v)))
                emit('literal_other_value', t)
    t = tree.copy()
    agg = next((a for a in t.find_all(*AGG) if a.parent_select is top(t)), None)
    if agg is not None:
        agg.replace(AGG[type(agg)](this=agg.this.copy()))
        emit('aggregate_swap', t)
    t = tree.copy()
    count = next((c for c in t.find_all(exp.Count) if c.parent_select is top(t) and not isinstance(c.this, exp.Star)), None)
    if count is not None:
        inner = count.this
        if isinstance(inner, exp.Distinct):
            if inner.expressions:
                count.set('this', inner.expressions[0].copy())
                emit('count_distinct_toggle', t)
        else:
            count.set('this', exp.Distinct(expressions=[inner.copy()]))
            emit('count_distinct_toggle', t)
    t = tree.copy()
    select = top(t)
    scope = next((s for s in traverse_scope(t) if s.expression is select), None)
    if select is not None and scope is not None:
        for projection in select.expressions:
            column = projection.this if isinstance(projection, exp.Alias) else projection
            source = scope.sources.get(column.table) if isinstance(column, exp.Column) else None
            if not isinstance(source, exp.Table):
                continue
            columns = list(tables.get(source.name.lower(), {}).get('columns', {}).values())
            others = [c for c, _ in columns if c.lower() != column.name.lower()]
            if others:
                column.set('this', exp.to_identifier(others[0], quoted=True))
                emit('swap_select_column', t)
                break
    t = tree.copy()
    if top(t) is not None:
        t.set('distinct', None if t.args.get('distinct') else exp.Distinct())
        emit('distinct_toggle', t)
    t = tree.copy()
    if top(t) is not None and t.args.get('order') is not None and t.args.get('limit') is not None:
        for o in t.args['order'].expressions:
            o.set('desc', not o.args.get('desc'))
            o.set('nulls_first', None)
        emit('order_flip', t)
    return out


# ---------------------------------------------------------------- grading

def matches(result, expected, by_order):
    return (result['status'] == 'ok' and expected is not None and expected.get('status') == 'ok'
            and same(result, expected, by_order))


def grade(results, task, first):
    """Verdicts (True = judged correct, None = not graded) under each protocol."""
    by_order = task['ordered_comparison']
    v = {}
    if task['kind'] == 'original':
        v['A'] = matches(results[first], task['original_result'], by_order)
        v['B'] = matches(results[first], task['sparse_results'][first], by_order)
    else:
        v['A'] = v['B'] = None   # rewrites do not exist in the original gold
    v['C1'] = matches(results[first], task['sparse_results'][first], by_order) \
        if task['buckets'][first] in ADMISSIBLE else None
    v['C3'] = all(matches(results[c], task['sparse_results'][c], by_order) for c in task['buckets']) \
        if task['admitted_all'] else None
    return v


def rates(rows, protocol, items=None):
    stats = Counter()
    for r in rows:
        if items is not None and r['task'] not in items:
            continue
        verdict = r['verdicts'][protocol]
        if verdict is None:
            stats['ungraded'] += 1
            continue
        stats['graded_' + r['label']] += 1
        if r['label'] == 'correct' and not verdict:
            stats['false_negative'] += 1
        if r['label'] == 'wrong' and verdict:
            stats['false_positive'] += 1
    c, w = stats['graded_correct'], stats['graded_wrong']
    return {'graded_correct': c, 'graded_wrong': w, 'ungraded': stats['ungraded'],
            'false_negatives': stats['false_negative'], 'false_positives': stats['false_positive'],
            'fn_rate': round(stats['false_negative'] / c, 4) if c else None,
            'fp_rate': round(stats['false_positive'] / w, 4) if w else None,
            'verdict_error_rate': round((stats['false_negative'] + stats['false_positive']) / (c + w), 4) if c + w else None}


def size_class(result):
    if result.get('status') != 'ok':
        return 'error'
    if result['empty_result'] or result['all_null'] or result['scalar_zero']:
        return 'degenerate'
    return 'one_row' if result['row_count'] == 1 else 'many_rows'


def validate(run, out=None, timeout=2, max_rows=20000, limit=None, seed=0):
    run = Path(run)
    out = Path(out) if out else run / 'grader_validation'
    if out.exists() and any(out.iterdir()):
        raise FileExistsError(f'{out} already contains results; choose another --out')
    manifest = json.loads((run / 'manifest.json').read_text())
    copies = [c['name'] for c in manifest['copies']]
    first = copies[0]
    worklist = {d['db_id'].lower(): d for d in json.loads(Path(manifest['databases']).read_text())}
    benchmark = {b['query_id']: b for b in read_jsonl(run / 'benchmark.jsonl')}

    tasks = []
    for i in read_jsonl(run / 'items.jsonl'):
        if i['bucket'] in ('unparseable', 'broken_on_clean', 'nondeterministic'):
            continue   # no trustworthy original answer, so no ground truth
        tasks.append({'id': i['query_id'], 'kind': 'original', 'db_id': i['db_id'], 'sql': i['gold_sql'],
                      'bucket': i['bucket'], 'ordered_comparison': i['ordered_comparison'],
                      'original_result': i['original_result'], 'sparse_results': i['sparse_results'],
                      'buckets': i['buckets'], 'admitted_all': i['query_id'] in benchmark})
    # Rewrites are graded only when they are part of the new gold (older runs always included them).
    with_rewrites = manifest.get('settings', {}).get('include_rewritten', True)
    for r in (read_jsonl(run / 'rewritten.jsonl') if with_rewrites else []):
        entry = benchmark.get(r['query_id'])
        tasks.append({'id': r['query_id'], 'kind': 'rewrite', 'db_id': r['db_id'], 'sql': r['gold_sql'],
                      'bucket': 'rewrite', 'original_result': r['original_result'],
                      'ordered_comparison': entry['ordered_comparison'] if entry
                      else ordered(sqlglot.parse_one(r['gold_sql'], read='duckdb')),
                      'sparse_results': r['sparse_results'], 'buckets': r['buckets'], 'admitted_all': entry is not None})
    if limit:
        tasks = random.Random(seed).sample(tasks, min(limit, len(tasks)))

    rows, discarded = [], Counter()
    with ExitStack() as stack:
        def open_db(path):
            con = stack.enter_context(duckdb.connect(path, read_only=True))
            con.execute('SET threads=1')
            return con
        original = open_db(manifest['original']['path'])
        sparse = {c['name']: open_db(c['path']) for c in manifest['copies']}
        schemas = {db: worklist[db]['duckdb_schema'] for db in {t['db_id'] for t in tasks}}
        # Predictions use the reference's real names; each file may name columns differently.
        reference = (manifest.get('reference') or manifest['original'])['path']
        ref_con = open_db(reference) if reference != manifest['original']['path'] else original
        tables = {db: schema_columns(ref_con, schema) for db, schema in schemas.items()}
        column_map = load_column_map(manifest.get('column_map'))
        names = {'original': Names(original, schemas, tables, column_map)}
        names.update({c: Names(con, schemas, tables, column_map) for c, con in sparse.items()})
        for n, task in enumerate(tasks):
            db = task['db_id']
            try:
                predictions = [('correct', k, s) for k, s in equivalents(task['sql'])]
                predictions += [('wrong', k, s) for k, s in mutants(task['sql'], original, tables[db],
                                                                     lambda text: names['original'].sql(text, db))]
            except (sqlglot.errors.SqlglotError, ValueError, KeyError) as error:
                discarded['generation_error'] += 1
                continue
            for label, kind, sql in predictions:
                on_original = execute(original, names['original'].sql(sql, db), timeout, max_rows)
                agrees = matches(on_original, task['original_result'], task['ordered_comparison'])
                if label == 'correct' and not agrees:
                    discarded['equivalent_differs_on_original'] += 1   # harness artifact, not ground truth
                    continue
                if label == 'wrong' and (agrees or on_original['status'] == 'timeout'):
                    discarded['mutant_not_proven_wrong'] += 1
                    continue
                results = {c: execute(con, names[c].sql(sql, db), timeout, max_rows) for c, con in sparse.items()}
                rows.append({'task': task['id'], 'task_kind': task['kind'], 'bucket': task['bucket'],
                             'label': label, 'type': kind, 'sql': sql,
                             'gold_size_on_copy': size_class(task['sparse_results'][first]),
                             'verdicts': grade(results, task, first)})
            if (n + 1) % 200 == 0:
                print(f'{n + 1}/{len(tasks)} tasks, {len(rows)} predictions', flush=True)

    originals = [r for r in rows if r['task_kind'] == 'original']
    c3_items = {r['task'] for r in originals if r['verdicts']['C3'] is not None}
    c1_items = {r['task'] for r in originals if r['verdicts']['C1'] is not None}

    def breakdown(key, protocols=PROTOCOLS, subset=rows):
        groups = defaultdict(list)
        for r in subset:
            groups[r[key]].append(r)
        return {g: {p: rates(rs, p) for p in protocols} for g, rs in sorted(groups.items())}

    report = {
        'run': str(run.resolve()), 'copies': copies, 'first_copy': first,
        'tasks': len(tasks), 'predictions': len(rows),
        'predictions_by_label': dict(Counter(r['label'] for r in rows)),
        'discarded': dict(discarded),
        'originals_only': {p: rates(originals, p) for p in PROTOCOLS},
        'same_items_as_C3': {p: rates(originals, p, c3_items) for p in PROTOCOLS},
        'same_items_as_C1': {p: rates(originals, p, c1_items) for p in ('A', 'B', 'C1')},
        **({'with_rewrites': {p: rates(rows, p) for p in ('C1', 'C3')}} if with_rewrites else {}),
        'by_mutation_type': breakdown('type', subset=originals),
        'by_bucket': breakdown('bucket', ('A', 'B'), originals),
        'by_gold_size_on_copy': breakdown('gold_size_on_copy', ('A', 'B', 'C1'), originals),
        'settings': {'timeout_seconds': timeout, 'max_rows': max_rows, 'limit': limit, 'seed': seed},
        'notes': [
            'Correct = meaning-preserving rewrite matching the gold on the original; wrong = mutation whose '
            'result differs from the gold on the original.',
            'A and B grade every original item; C1/C3 grade only admitted items, so compare coverage and '
            'the same_items_* sections, not only the headline rates.',
            'B and C1 use the first copy; C3 requires a match on every copy.',
            'inner_to_left can be a defensible reading of an ambiguous original question; see by_mutation_type.',
        ],
    }
    out.mkdir(parents=True, exist_ok=True)
    with open(out / 'predictions.jsonl', 'w') as stream:
        for r in rows:
            stream.write(json.dumps(r, ensure_ascii=False) + '\n')
    (out / 'report.json').write_text(json.dumps(report, indent=2) + '\n')
    print_table(report)
    return report


def print_table(report):
    def line(title, section):
        print(f'\n{title}')
        print(f'{"":4} {"graded":>8} {"ungraded":>9} {"FN rate":>8} {"FP rate":>8} {"errors":>8}')
        for p, r in section.items():
            graded = r['graded_correct'] + r['graded_wrong']
            fmt = lambda x: '-' if x is None else f'{x:.1%}'
            print(f'{p:4} {graded:>8} {r["ungraded"]:>9} {fmt(r["fn_rate"]):>8} {fmt(r["fp_rate"]):>8} '
                  f'{fmt(r["verdict_error_rate"]):>8}')
    print(f'{report["predictions"]} predictions {report["predictions_by_label"]}; discarded {report["discarded"]}')
    line('All original items (C grades only admitted ones)', report['originals_only'])
    line('Same items as C3', report['same_items_as_C3'])
    if 'with_rewrites' in report:
        line('C including rewrites', report['with_rewrites'])


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--run', type=Path, required=True, help='output directory of rebucket_sparse_gold.py')
    ap.add_argument('--out', type=Path)
    ap.add_argument('--timeout', type=float, default=2)
    ap.add_argument('--max-rows', type=int, default=20000)
    ap.add_argument('--limit', type=int, help='random sample of tasks, for a quick run')
    ap.add_argument('--seed', type=int, default=0)
    args = ap.parse_args()
    validate(args.run, args.out, args.timeout, args.max_rows, args.limit, args.seed)


if __name__ == '__main__':
    main()
