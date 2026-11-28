"""Shared source-schema, relationship, and mask utilities for sparse NL evaluation.

Database discovery is local/cache-only. Trusted relationship labels come from
benchmark metadata and original SQL, independently of pipeline predictions.
"""
import hashlib
import json
import re
from collections import defaultdict
from pathlib import Path

from sparse_conditions import q

ROOT = Path(__file__).resolve().parents[1]
BASES = ("spider", "bird", "beaver", "kaggledbqa", "fiben")
ANSWERS_FORMAT = 'sparse_sql_answers_v1'


def answer_context(document):
    """Read snapshot identity, while accepting historical experiment metadata."""
    return document.get('input_snapshot') or document.get('sparse_condition', {})


def read(path):
    return json.loads(Path(path).read_text())


def stable_id(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()[:20]


def local_database(filename, directory=None):
    candidates = [Path(directory) / filename] if directory else []
    candidates.append(ROOT.parent / "data/decode-join-duckdb" / filename)
    for p in candidates:
        if p.is_file():
            return p.resolve()
    from huggingface_hub import try_to_load_from_cache
    cached = try_to_load_from_cache("SuhxsReddy/decode-join-duckdb", filename, repo_type="dataset")
    if isinstance(cached, str) and Path(cached).is_file():
        return Path(cached).absolute()  # keep snapshot revision in provenance
    raise FileNotFoundError(f"No local/cached {filename}; use --db-dir or download the benchmark first")


def relation(pairs, provenance):
    return {"pairs": [[list(a), list(b)] for a, b in pairs], "provenance": provenance}


def sql_relationships(con, base, db):
    """Trusted labels only; never consume inferred pipeline joins."""
    schema = db["duckdb_schema"]
    if base in ("bird", "spider"):
        rows = con.execute(f"SELECT t.table_name, t.metadata_json FROM {q(base + '_metadata')}.table_info t "
                           f"JOIN {q(base + '_metadata')}.files f USING (source_path) "
                           "WHERE f.duckdb_schema = ?", [schema]).fetchall()
        info = {t: json.loads(m) for t, m in rows}
        pk = {t.lower(): [c["name"] for c in sorted(m["table_xinfo"], key=lambda c: c["pk"]) if c["pk"]]
              for t, m in info.items()}
        out = []
        for t, m in info.items():
            groups = defaultdict(list)
            for fk in m["foreign_key_list"]:
                groups[fk["id"]].append(fk)
            for group in groups.values():
                pairs = []
                for fk in sorted(group, key=lambda x: x["seq"]):
                    target = fk["to"] or pk[fk["table"].lower()][fk["seq"]]
                    pairs.append(((t, fk["from"]), (fk["table"], target)))
                out.append(relation(pairs, f"{base}_metadata.foreign_key_list"))
        return out
    if base == "fiben":
        text = (ROOT / "data/fiben/FIBEN.sql").read_text()
        pattern = r"ALTER\s+TABLE\s+(\w+)\s+ADD\s+(?:CONSTRAINT\s+\w+\s+)?FOREIGN\s+KEY\s*\(([^)]+)\)\s*REFERENCES\s+(\w+)\s*\(([^)]+)\)"
        return [relation([((a, x.strip()), (b, y.strip())) for x, y in zip(ac.split(','), bc.split(','))],
                         "data/fiben/FIBEN.sql") for a, ac, b, bc in re.findall(pattern, text, re.I)]
    if base == "kaggledbqa":
        entries = read(ROOT / "out/sparse_filtered/kaggledbqa_relationships.json")["databases"]
        return next(x["relationships"] for x in entries if x["db_id"].lower() == db["db_id"].lower())
    # BEAVER DDL contains composite keys; preserve their conjunctions.
    out = []
    for table, definition in con.execute(
            "SELECT table_name, definition_json FROM beaver_metadata.source_tables WHERE source_db = ?",
            [db["db_id"]]).fetchall():
        for line in json.loads(definition).get("constraints", []):
            m = re.search(r"FOREIGN KEY \(([^)]+)\) REFERENCES `([^`]+)` \(([^)]+)\)", line)
            if m:
                clean = lambda s: [v.strip().strip('`') for v in s.split(',')]
                out.append(relation([((table, a), (m[2], b)) for a, b in zip(clean(m[1]), clean(m[3]))],
                                    "beaver_metadata.source_tables DDL"))
    if out:
        return out
    # DW has no declared FKs. Use annotated SQL equality joins, not recovered edges.
    from grade_beaver import query_joins
    rows = con.execute(f"SELECT sql FROM beaver_metadata.{q('queries_' + db['db_id'])}").fetchall()
    for pair in query_joins([{"db_id": db["db_id"], "gold_sql": sql, "dialect": "oracle"}
                             for sql, in rows], db["db_id"]):
        a, b = sorted(pair)
        out.append(relation([(a, b)], f"beaver_metadata.queries_{db['db_id']} SQL equality"))
    return out


def canonical_relationships(con, schema, tables, rels):
    columns = con.execute("SELECT table_name, column_name FROM information_schema.columns "
                          "WHERE table_schema = ? ORDER BY table_name, ordinal_position", [schema]).fetchall()
    actual = {(t.lower(), c.lower()): (t, c) for t, c in columns if t in tables}
    out, seen, skipped = [], set(), 0
    for r in rels:
        try:
            pairs = [(actual[tuple(v.lower() for v in a)], actual[tuple(v.lower() for v in b)])
                     for a, b in r["pairs"]]
        except KeyError:
            skipped += 1
            continue
        if not pairs or pairs[0][0][0] == pairs[0][1][0]:
            skipped += 1  # self-joins need alias-aware gold; leave them out explicitly
            continue
        if len({a[0] for a, b in pairs}) != 1 or len({b[0] for a, b in pairs}) != 1:
            raise ValueError("A relationship must connect exactly two tables")
        key = tuple(sorted(tuple(sorted((a, b))) for a, b in pairs))
        if key not in seen:
            seen.add(key)
            out.append(relation(pairs, r["provenance"]))
    counts = {t: con.execute(f"SELECT count(*) FROM {q(schema)}.{q(t)}").fetchone()[0] for t in tables}
    for r in out:
        r['clean_tables_have_rows'] = all(counts[v[0]] for pair in r['pairs'] for v in pair)
    return sorted(out, key=lambda r: (not r['clean_tables_have_rows'], stable_id(r))), skipped


def column_names(con, schema, tables, obfuscated):
    out = {}
    for t, c, pos in con.execute("SELECT table_name, column_name, ordinal_position FROM information_schema.columns "
                                "WHERE table_schema = ? ORDER BY table_name, ordinal_position", [schema]).fetchall():
        if t in tables:
            out[(t, c)] = f"col_{pos:03d}" if obfuscated else c
    return out


def perturbation_columns(con, schema, rels):
    """Match sparsity_sweep.orient on the clean data, including dual-role keys."""
    stats = {}
    for t,c in sorted({tuple(v) for r in rels for pair in r["pairs"] for v in pair}):
        stats[(t,c)] = con.execute(f"SELECT count(*), count({q(c)}), count(DISTINCT {q(c)}) "
                                   f"FROM {q(schema)}.{q(t)}").fetchone()
    sources, targets = set(), set()
    for r in rels:
        for pair in r["pairs"]:
            a,b = sorted(tuple(v) for v in pair)
            ra, na, da = stats[a]
            rb, nb, db = stats[b]
            if na > 0 and da == na and (not (nb > 0 and db == nb) or ra > rb):
                source, target = b,a
            else:
                source, target = a,b
            sources.add(source); targets.add(target)
    return sources, targets
