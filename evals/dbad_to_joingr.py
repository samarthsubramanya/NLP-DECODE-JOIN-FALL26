"""The authors' DBAutoDoc output (state.json: PKs, FKs, table and column descriptions) as a JoinGR graph,
built the same way as ours (poc/export.py + export_joingr.edge_purpose), so score_joingr.py can grade it.

    python evals/dbad_to_joingr.py <state.json> <names.json> <dataset> <db> <run>
writes out/joingr/<dataset>/<run>/<db>.json; then: python evals/score_joingr.py pipeline <dataset> <run>

DBAutoDoc writes no short semantic names, so those stay empty; its descriptions fill column_purpose.
"""
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT), str(ROOT / "src")]
from export_joingr import edge_purpose   # noqa: E402
from poc import export                   # noqa: E402
from primary_keys import load_profile, work_list   # noqa: E402


def main(state_path, names_path, dataset, db_id, run):
    state, names = json.loads(Path(state_path).read_text()), json.loads(Path(names_path).read_text())
    db = next(d for d in work_list(type("A", (), {"dataset": dataset, "databases": [db_id]})) if d["db_id"] == db_id)
    profile = load_profile(dataset, db)
    t_of = {t.lower(): t for t in profile["tables"]}
    c_of = {t: {c.lower(): c for c in v["columns"]} for t, v in profile["tables"].items()}

    def real(t, c=None):   # Postgres name (maybe shortened) -> profile's table / column
        m = names.get(t, {})
        rt = t_of[m.get("table", t).lower()]
        return rt if c is None else (rt, c_of[rt].get(m.get("columns", {}).get(c, c).lower()))

    keys, desc, edges, bad = {"tables": {t: {"primary_key": None} for t in profile["tables"]}}, {"tables": {}}, [], []
    for t in state["schemas"][0]["tables"]:
        rt = real(t["name"])
        cols = {}
        for c in t["columns"]:
            _, rc = real(t["name"], c["name"])
            cols[rc] = {"name": "", "description": c.get("description") or ""}
            if c.get("isPrimaryKey") and keys["tables"][rt]["primary_key"] is None:
                keys["tables"][rt]["primary_key"] = rc   # ponytail: first PK column of a composite key, as ours is single-column
            r = c.get("foreignKeyReferences")
            if c.get("isForeignKey") and r:
                gt, gc = real(r["table"], r.get("referencedColumn") or r["column"])
                if gc is None:   # FK to a column the target table does not have: no node to join
                    bad.append(f"{rt}.{rc} -> {gt}.{r.get('referencedColumn') or r['column']}")
                    continue
                edges.append({"source": {"table": rt, "column": rc}, "target": {"table": gt, "column": gc}})
        desc["tables"][rt] = {"table": {"name": "", "purpose": t.get("description") or ""}, "columns": cols}

    joins = {"graphs": {"llm": edges}}
    g = export.build({db_id: {"profiles": profile, "keys": keys, "joins": joins, "descriptions": desc}}, "llm+desc",
                     {"export": {"table_key": "{db}.{table}"}})
    for e in edges:
        a = export.node_id(f"{db_id}.{e['source']['table']}.{e['source']['column']}")
        b = export.node_id(f"{db_id}.{e['target']['table']}.{e['target']['column']}")
        eid = export.edge_id(a, b)
        g["edges"][eid]["edge_purpose"] = g["edge_to_nodes"][eid]["edge_purpose"] = edge_purpose(e, desc)
    out = ROOT / "out/joingr" / dataset / run
    out.mkdir(parents=True, exist_ok=True)
    (out / f"{db_id}.json").write_text(json.dumps(g, ensure_ascii=False))
    print(f"{db_id}: {len(g['nodes'])} nodes, {len(edges)} FKs, "
          f"{sum(v is not None for v in (x['primary_key'] for x in keys['tables'].values()))} PKs, "
          f"{sum(bool(c['description']) for t in desc['tables'].values() for c in t['columns'].values())} described columns, {len(bad)} FKs to missing columns: {bad[:5]}")


if __name__ == "__main__":
    main(*sys.argv[1:6])
