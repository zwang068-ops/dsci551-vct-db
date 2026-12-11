"""
Reproducible load: schema.sql, then every CSV in foreign-key-safe order.

    python -m src.load              # rebuild the database from ./data
    python -m src.load --no-schema  # reload data into the existing schema

Idempotent: it drops and recreates the database unless --no-schema is given.
"""

from __future__ import annotations

import argparse
import csv
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

import db  # noqa: E402
import inventory  # noqa: E402
from build_csv import COLUMNS  # noqa: E402

DATA = ROOT / "data"
SCHEMA = ROOT / "schema.sql"

# foreign keys dictate the order
LOAD_ORDER = [
    "map", "agent", "team", "player", "event", "series",
    "veto_action", "game", "game_half", "round",
    "player_game_agent", "player_game_stat",
]

BATCH = 2000


def run_schema(path: Path = SCHEMA) -> None:
    sql = path.read_text(encoding="utf-8")
    conn = db.connect(with_db=False)
    try:
        cur = conn.cursor()
        for stmt in _split_statements(sql):
            cur.execute(stmt)
        print(f"schema applied from {path.name}")
    finally:
        conn.close()


def _split_statements(sql: str) -> list[str]:
    out, buf = [], []
    for line in sql.splitlines():
        s = line.strip()
        if not s or s.startswith("--"):
            continue
        buf.append(line)
        if s.endswith(";"):
            stmt = "\n".join(buf).strip().rstrip(";")
            if stmt:
                out.append(stmt)
            buf = []
    if buf:
        tail = "\n".join(buf).strip().rstrip(";")
        if tail:
            out.append(tail)
    return out


def _clean(value: str, column: str) -> object:
    if value is None or value == "" or value == "None":
        return None
    return value


def load_table(conn, table: str, path: Path) -> int:
    cols = COLUMNS[table]
    ident = f"`{table}`"
    placeholders = ", ".join(["%s"] * len(cols))
    collist = ", ".join(f"`{c}`" for c in cols)
    sql = f"INSERT INTO {ident} ({collist}) VALUES ({placeholders})"

    cur = conn.cursor()
    total = 0
    with path.open(newline="", encoding="utf-8") as fh:
        reader = csv.DictReader(fh)
        batch: list[tuple] = []
        for row in reader:
            batch.append(tuple(_clean(row.get(c), c) for c in cols))
            if len(batch) >= BATCH:
                cur.executemany(sql, batch)
                total += len(batch)
                batch = []
        if batch:
            cur.executemany(sql, batch)
            total += len(batch)
    return total


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", type=Path, default=DATA)
    ap.add_argument("--no-schema", action="store_true",
                    help="keep the existing schema, just reload rows")
    args = ap.parse_args(argv)

    print(f"MySQL {db.server_version()}")

    if not args.no_schema:
        run_schema()

    conn = db.connect(autocommit=False)
    try:
        cur = conn.cursor()
        cur.execute("SET FOREIGN_KEY_CHECKS = 0")
        if args.no_schema:
            for t in reversed(LOAD_ORDER):
                cur.execute(f"DELETE FROM `{t}`")
        grand = 0
        for table in LOAD_ORDER:
            path = args.data / f"{table}.csv"
            if not path.exists():
                print(f"  {table:<20} (no csv, skipped)")
                continue
            n = load_table(conn, table, path)
            grand += n
            print(f"  {table:<20} {n:>8,}")
        cur.execute("SET FOREIGN_KEY_CHECKS = 1")
        conn.commit()
        print(f"loaded {grand:,} rows")

        # one compact layout and full-page statistics, so sizes and the
        # optimizer's estimates are the same however the data got here
        inventory.rebuild(cur)
        inventory.stabilise_stats(cur)
        print()
        print(inventory.format_inventory(inventory.inventory(cur, db.DATABASE)))
    finally:
        conn.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
