"""
Offline smoke test: load the CSVs into a throwaway SQLite database, transpile
the MySQL workload with sqlglot, and run every query.

This proves the query LOGIC returns sensible rows without needing a MySQL
server. It does NOT validate the physical-design work: EXPLAIN ANALYZE, index
selection and join algorithms are MySQL-specific and must be run with
src/experiments.py against the real server.

Column types are read out of schema.sql so SQLite applies the same integer and
real affinities MySQL would; without that, every CSV value lands as TEXT and
integer predicates silently match nothing.

    python tests/smoke_sqlite.py
"""

from __future__ import annotations

import csv
import sqlite3
import sys
from pathlib import Path

import sqlglot
from sqlglot import exp as E

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

import queries  # noqa: E402
from build_csv import COLUMNS  # noqa: E402
from load import LOAD_ORDER  # noqa: E402

DATA = ROOT / "data"
SCHEMA = ROOT / "schema.sql"

# Parameters sized for the one-match fixture, where the production defaults
# (min 20 maps, min 30 maps) would correctly return nothing.
SMOKE_PARAMS = {
    "Q1": ("Breeze", 1),
    "Q3": (1,),
    "Q5": (1,),
}

# SQLite cannot combine DISTINCT with ORDER BY/SEPARATOR inside GROUP_CONCAT;
# MySQL can. Only the aggregate differs, so the rest of the query is unchanged.
SQLITE_REWRITES = {
    "Q1": (
        "GROUP_CONCAT(DISTINCT a.name ORDER BY a.name SEPARATOR ' / ')",
        "GROUP_CONCAT(DISTINCT a.name)",
    ),
}


def sqlite_types() -> dict[str, dict[str, str]]:
    """{table: {column: INTEGER|REAL|TEXT}} derived from schema.sql."""
    out: dict[str, dict[str, str]] = {}
    for stmt in sqlglot.parse(SCHEMA.read_text(), read="mysql"):
        if not isinstance(stmt, E.Create) or not isinstance(stmt.this, E.Schema):
            continue
        table = stmt.this.this.name
        cols: dict[str, str] = {}
        for c in stmt.this.expressions:
            if not isinstance(c, E.ColumnDef):
                continue
            t = (c.kind.sql(dialect="mysql").upper() if c.kind else "TEXT")
            if "INT" in t:
                cols[c.name] = "INTEGER"
            elif "DECIMAL" in t or "FLOAT" in t or "DOUBLE" in t:
                cols[c.name] = "REAL"
            else:
                cols[c.name] = "TEXT"
        out[table] = cols
    return out


def build_db() -> sqlite3.Connection:
    types = sqlite_types()
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    for t in LOAD_ORDER:
        cols = COLUMNS[t]
        coltypes = types.get(t, {})
        ddl_cols = ", ".join(f'"{c}" {coltypes.get(c, "TEXT")}' for c in cols)
        conn.execute(f'CREATE TABLE "{t}" ({ddl_cols})')

        path = DATA / f"{t}.csv"
        if not path.exists():
            continue

        def cast(v: str, col: str):
            if v in ("", "None", None):
                return None
            kind = coltypes.get(col, "TEXT")
            try:
                if kind == "INTEGER":
                    return int(v)
                if kind == "REAL":
                    return float(v)
            except ValueError:
                return None
            return v

        with path.open(newline="", encoding="utf-8") as fh:
            rows = [tuple(cast(r[c], c) for c in cols) for r in csv.DictReader(fh)]
        if rows:
            ph = ",".join("?" * len(cols))
            conn.executemany(f'INSERT INTO "{t}" VALUES ({ph})', rows)
    conn.commit()
    return conn


def main() -> int:
    conn = build_db()
    errors, empty = 0, []
    for key, q in queries.WORKLOAD.items():
        sql = q.sql
        if key in SQLITE_REWRITES:
            old, new = SQLITE_REWRITES[key]
            sql = sql.replace(old, new)
        params = SMOKE_PARAMS.get(key, q.params)
        sqlite_sql = sqlglot.transpile(
            sql.replace("%s", "?"), read="mysql", write="sqlite"
        )[0]
        try:
            rows = conn.execute(sqlite_sql, params).fetchall()
        except Exception as exc:  # noqa: BLE001
            errors += 1
            print(f"{key}: ** ERROR ** {exc}")
            continue
        flag = "" if rows else "   (no rows at fixture size)"
        if not rows:
            empty.append(key)
        print(f"\n{key}  {q.question}")
        print(f"      -> {len(rows)} row(s){flag}")
        for r in rows[:3]:
            print("      ", {k: r[k] for k in r.keys()})

    print(f"\nerrors: {errors}   empty: {empty or 'none'}")
    return 1 if errors else 0


if __name__ == "__main__":
    raise SystemExit(main())
