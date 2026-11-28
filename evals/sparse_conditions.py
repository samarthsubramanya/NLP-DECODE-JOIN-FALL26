"""Shared perturbations for the sparsity sweep and sparse retrieval gold builder."""
import math


POINTS = [("clean", 0)] + [("pk_null", r) for r in (0.001, 0.01, 0.1)] + \
         [("fk_null", r) for r in (0.5, 0.9)] + [("row_sample", r) for r in (0.5, 0.1)]


def q(name):
    return '"' + name.replace('"', '""') + '"'


def pick(table, n, seed, schema='s'):
    return f"SELECT rowid FROM {q(schema)}.{q(table)} ORDER BY hash(rowid, {int(seed)}) LIMIT {int(n)}"


def perturb(con, mode, rate, cols, tables, seed, schema='s'):
    if mode not in {"clean", "pk_null", "fk_null", "row_sample"}:
        raise ValueError(f"Unknown sparse mode: {mode}")
    if not 0 <= rate <= 1:
        raise ValueError("rate must be between 0 and 1")
    if mode in ("pk_null", "fk_null"):
        for t, c in cols:
            rows = con.execute(f"SELECT count(*) FROM {q(schema)}.{q(t)}").fetchone()[0]
            if rows:
                con.execute(f"UPDATE {q(schema)}.{q(t)} SET {q(c)} = NULL WHERE rowid IN "
                            f"({pick(t, max(1, round(rate * rows)), seed, schema)})")
    elif mode == "row_sample":
        for t in tables:
            rows = con.execute(f"SELECT count(*) FROM {q(schema)}.{q(t)}").fetchone()[0]
            con.execute(f"DELETE FROM {q(schema)}.{q(t)} WHERE rowid NOT IN "
                        f"({pick(t, max(1, math.ceil(rate * rows)), seed, schema)})")
