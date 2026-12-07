"""Show the rows of BEAVER tables, with exact-duplicate rows grouped and counted.

Examples:
    # duplicated rows of every table known to have duplicates
    python data/beaver/show_duplicate_rows.py

    # one table, top 20 duplicate groups
    python data/beaver/show_duplicate_rows.py -t PERSON_AUTH_AREA -n 20

    # 30 random rows of a table (duplicated or not), with each row's copy count
    python data/beaver/show_duplicate_rows.py -t MOIRA_LIST --sample 30

    # also write the output for each table to a CSV file
    python data/beaver/show_duplicate_rows.py --csv-dir out/beaver_dups
"""
import argparse
from pathlib import Path

import duckdb
import pandas as pd

ROOT = Path(__file__).resolve().parents[2]
DEFAULT_DB = ROOT.parent / "data" / "decode-join-duckdb" / "decode_join_obfuscated.duckdb"

# Tables with exact-duplicate rows (found 2026-12-04, all in beaver_dw).
DUP_TABLES = [
    "PERSON_AUTH_AREA", "SUBJECT_IAP_SCHEDULE", "MOIRA_LIST_OWNER", "MOIRA_LIST",
    "LIBRARY_RESERVE_CATALOG", "IAP_SUBJECT_SESSION", "ZPM_ROOMS_LOAD",
    "MIT_STUDENT_DIRECTORY", "SPACE_DETAIL", "TIP_MATERIAL", "FCLT_ROOMS",
]


def query(con, sql):
    rel = con.sql(sql)
    return pd.DataFrame(rel.fetchall(), columns=rel.columns)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--db", default=str(DEFAULT_DB), help="DuckDB file (default: %(default)s)")
    ap.add_argument("--schema", default="beaver_dw", help="schema (default: %(default)s)")
    ap.add_argument("-t", "--table", nargs="+", default=DUP_TABLES, help="table name(s); default: the 11 tables with duplicates")
    ap.add_argument("-n", "--limit", type=int, default=10, help="duplicate groups to show per table (default: %(default)s)")
    ap.add_argument("--sample", type=int, default=0, help="show N random rows instead of the duplicate groups")
    ap.add_argument("--csv-dir", help="also write each table's output to <dir>/<table>.csv")
    ap.add_argument("--width", type=int, default=40, help="truncate cell text to this many characters (default: %(default)s)")
    args = ap.parse_args()

    con = duckdb.connect(args.db, read_only=True)
    con.sql("set preserve_insertion_order=false")
    pd.set_option("display.max_columns", None)
    pd.set_option("display.width", 250)
    pd.set_option("display.max_colwidth", args.width)

    for t in args.table:
        q = f'"{args.schema}"."{t}"'
        total, distinct = con.sql(f"select count(*), count(distinct hash(__t)) from {q} __t").fetchall()[0]
        print(f"\n=== {args.schema}.{t}: {total} rows, {distinct} distinct, {total - distinct} extra copies ===")

        # row_no = position of the row in the table; copies = how many times this exact row appears
        counted = f"""select __t.rowid + 1 as row_no, *,
                             count(*) over (partition by hash(__t)) as copies,
                             hash(__t) as __h
                      from {q} __t"""
        if args.sample:
            df = query(con, f"select * from ({counted}) using sample reservoir({args.sample} rows) repeatable (0)")
            df = df.sort_values("row_no")
        else:
            # every physical copy of the top --limit duplicated rows, copies listed next to each other
            df = query(con, f"""
                with c as ({counted}),
                top as (select __h, dense_rank() over (order by copies desc, __h) as dup_group
                        from (select distinct __h, copies from c where copies > 1)
                        qualify dup_group <= {args.limit})
                select top.dup_group, c.* from c join top using (__h)
                order by dup_group, row_no""")
        if df.empty:
            print("(no duplicated rows)")
            continue
        # put the id columns first, drop columns that are empty in every shown row
        lead = [c for c in ("dup_group", "row_no", "copies") if c in df.columns]
        df = df[lead + [c for c in df.columns if c not in lead and c != "__h"]].dropna(axis=1, how="all")
        print(df.to_string(index=False))
        if args.csv_dir:
            out = Path(args.csv_dir)
            out.mkdir(parents=True, exist_ok=True)
            df.to_csv(out / f"{t}.csv", index=False)


if __name__ == "__main__":
    main()
