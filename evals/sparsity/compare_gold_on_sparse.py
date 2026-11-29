"""Does a sparse gold question set behave like the original benchmark SQL on the same sparse data? (hp)

For every question in a sparse gold set (e.g. out/sparse_filtered/bird_stripped/questions.jsonl on a branch), run
    original  the benchmark's own SQL (`original_sql`, transpiled from `original_dialect` to DuckDB) on the
              documented sparse copy
    gold      the set's rewritten SQL (`gold_sql`) on the matching sparse copy of the set's dataset (stripped/obfuscated)
and compare status (ok / empty / error) and the result rows (as a multiset; floats rounded to 6 places).
If both agree, the sparse gold reproduces the original benchmark on sparse data, and any empty answer or error
comes from the sparse data (or the original SQL), not from the rewrite.

    python evals/sparsity/compare_gold_on_sparse.py --gold-root ../ush-test/out/sparse_filtered \
        --variants ~/code/sparse-variants --levels medium hard --datasets bird spider fiben kaggledbqa beaver

Prints one row per dataset x level; writes <out>/<dataset>__<level>.jsonl with every question that disagrees.
Read-only on every database.
"""
import argparse
import json
import threading
from collections import Counter
from pathlib import Path

import common  # noqa: F401  (sys.path)
from common import ROOT, work_list

TIMEOUT, MAX_ROWS = 10.0, 100_000


def norm(v):
    if isinstance(v, float):
        return round(v, 6)
    return str(v) if v is not None and not isinstance(v, (int, str, bool)) else v


def run(con, sql, schema):
    """('ok'|'empty'|'error'|'timeout', Counter of rows or error text)."""
    timer = threading.Timer(TIMEOUT, con.interrupt)
    timer.start()
    try:
        con.execute(f"SET search_path = '{schema}'")
        rows = con.execute(sql).fetchmany(MAX_ROWS + 1)
    except Exception as e:   # noqa: BLE001
        msg = str(e)
        return ("timeout" if "INTERRUPT" in msg.upper() else "error"), msg.splitlines()[0][:200]
    finally:
        timer.cancel()
    if not rows:
        return "empty", Counter()
    return "ok", Counter(tuple(norm(v) for v in r) for r in rows)


def transpile(sql, dialect):
    import sqlglot
    if not dialect or dialect == "duckdb":
        return sql
    return sqlglot.transpile(sql, read=dialect, write="duckdb")[0]


def compare(dataset, level_dir, gold_root, out_dir):
    import duckdb
    base = dataset.rsplit("_", 1)[0]
    qs = [json.loads(line) for line in (Path(gold_root) / dataset / "questions.jsonl").read_text().splitlines() if line.strip()]
    schema_of = {d["db_id"]: d["duckdb_schema"] for d in work_list(base)}
    doc = duckdb.connect(str(Path(level_dir) / work_list(base)[0]["duckdb_file"]), read_only=True)
    var = duckdb.connect(str(Path(level_dir) / work_list(dataset)[0]["duckdb_file"]), read_only=True)
    tally, diffs = Counter(), []
    for q in qs:
        schema = schema_of.get(q["db_id"]) or next((v for k, v in schema_of.items() if k.lower() == q["db_id"].lower()), None)
        try:
            o_sql = transpile(q["original_sql"], q.get("original_dialect"))
            o_status, o_rows = run(doc, o_sql, schema)
        except Exception as e:   # noqa: BLE001  (sqlglot cannot read the original)
            o_status, o_rows = "transpile_error", str(e).splitlines()[0][:200]
        g_status, g_rows = run(var, q["gold_sql"], schema)
        if o_status == g_status == "ok":
            key = "same_rows" if o_rows == g_rows else ("tie_or_order" if "LIMIT" in q["gold_sql"].upper() else "different_rows")
        elif o_status == g_status:
            key = f"both_{o_status}"
        else:
            key = f"original_{o_status}__gold_{g_status}"
        tally[key] += 1
        if key not in ("same_rows", "both_empty"):
            diffs.append({"query_id": q["query_id"], "db_id": q["db_id"], "outcome": key,
                          "original": o_rows if isinstance(o_rows, str) else sum(o_rows.values()),
                          "gold": g_rows if isinstance(g_rows, str) else sum(g_rows.values()),
                          "question": q["question"][:200]})
    doc.close()
    var.close()
    out = Path(out_dir) / f"{dataset}__{Path(level_dir).name}.jsonl"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text("".join(json.dumps(d, default=str) + "\n" for d in diffs))
    return len(qs), tally, out


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--gold-root", required=True, help="folder with <dataset>/questions.jsonl, e.g. ../ush-test/out/sparse_filtered")
    ap.add_argument("--variants", default=str(ROOT.parent / "sparse-variants"))
    ap.add_argument("--levels", nargs="+", default=["medium", "hard"])
    ap.add_argument("--datasets", nargs="+", default=["bird", "spider", "fiben", "kaggledbqa", "beaver"])
    ap.add_argument("--setting", default="stripped", choices=["stripped", "obfuscated"])
    ap.add_argument("--out", default=str(ROOT / "out" / "sparsity" / "gold_compare"))
    args = ap.parse_args()
    for level in args.levels:
        for base in args.datasets:
            ds = f"{base}_{args.setting}"
            n, t, out = compare(ds, Path(args.variants) / level, args.gold_root, args.out)
            agree = t["same_rows"] + t["both_empty"] + t["both_error"]
            print(f"{level:6s} {ds:22s} {n:5d} questions | agree {agree:5d} ({agree / n:.0%}) | " +
                  ", ".join(f"{k} {v}" for k, v in t.most_common() if k not in ("same_rows", "both_empty", "both_error")) +
                  f" | both empty {t['both_empty']}, both error {t['both_error']}")
    print(f"disagreements: {args.out}/<dataset>__<level>.jsonl")


if __name__ == "__main__":
    main()
