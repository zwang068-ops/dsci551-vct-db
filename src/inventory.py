"""
Exact row counts and on-disk size for every table, in one fixed order.

One function feeds the loader's report, the app's Overview and the results
summary, so the same number shows up everywhere.

Two things make information_schema misleading out of the box, and both are
handled here:

* TABLE_ROWS is an estimate built from a random sample of 20 pages. For the
  fact table, which holds exactly 58,120 rows, it read 86,688 on MySQL 26.10,
  and four consecutive ANALYZE runs in a MySQL 8.0.46 test gave 65,940,
  50,332, 50,719 and 52,886. Row counts therefore come from COUNT(*), never
  from information_schema.
* Sizes are cached for up to a day (information_schema_stats_expiry), so
  straight after a load they can read near zero. The session setting below
  turns the cache off.

stabilise_stats() raises the sample to cover every page of every table. The
largest table is about 420 pages, so 1,000 makes the optimizer's statistics
exact and identical on every ANALYZE, which is what lets the experiments be
rerun and give the same plan costs.

rebuild() gives every table one canonical physical layout. Loading row by row
leaves pages part-empty, and building and dropping experiment indexes leaves
extra space allocated, so the measured size depended on what ran before it
(in a MySQL 8.0.46 test: 20.67 MB straight after a load, 14.55 MB after the
experiments, 13.04 MB after a rebuild, whatever came first). The loader and
the experiment harness both finish with a rebuild, so every reading of the
size agrees and every experiment starts from the same layout.
"""

from __future__ import annotations

STATS_SAMPLE_PAGES = 1000

# (table, what it is). Competition hierarchy top-down, then the people and
# teams that cross it, then the small seeded reference tables.
ORDER: list[tuple[str, str]] = [
    ("event", "competition"),
    ("series", "competition"),
    ("veto_action", "competition"),
    ("game", "competition"),
    ("game_half", "competition"),
    ("round", "competition"),
    ("player_game_stat", "fact table"),
    ("player_game_agent", "bridge"),
    ("team", "competitor"),
    ("player", "competitor"),
    ("map", "reference"),
    ("agent", "reference"),
]


def stabilise_stats(cur) -> None:
    """Full-page statistics on every table, then refresh them."""
    for table, _ in ORDER:
        cur.execute(f"ALTER TABLE `{table}` STATS_SAMPLE_PAGES = {STATS_SAMPLE_PAGES}")
    analyze(cur)


def rebuild(cur) -> None:
    """Rebuild every table compactly (InnoDB's OPTIMIZE TABLE), then refresh stats."""
    for table, _ in ORDER:
        cur.execute(f"ALTER TABLE `{table}` FORCE")
    analyze(cur)


def analyze(cur) -> None:
    for table, _ in ORDER:
        cur.execute(f"ANALYZE TABLE `{table}`")
        cur.fetchall()


def inventory(cur, database: str) -> list[dict]:
    """One row per table: exact rows, size in MB, in ORDER."""
    cur.execute("SET SESSION information_schema_stats_expiry = 0")
    cur.execute("""
        SELECT table_name,
               ROUND((data_length + index_length) / 1024 / 1024, 2)
        FROM information_schema.tables
        WHERE table_schema = %s
    """, (database,))
    size = {name.lower(): float(mb or 0) for name, mb in cur.fetchall()}

    out = []
    for table, kind in ORDER:
        cur.execute(f"SELECT COUNT(*) FROM `{table}`")
        out.append({
            "table": table,
            "kind": kind,
            "rows": int(cur.fetchone()[0]),
            "mb": size.get(table, 0.0),
        })
    return out


def format_inventory(rows: list[dict]) -> str:
    total_rows = sum(r["rows"] for r in rows)
    total_mb = round(sum(r["mb"] for r in rows), 2)
    lines = [f"{'table':<20} {'kind':<12} {'rows':>9} {'MB':>7}",
             "-" * 51]
    for r in rows:
        lines.append(f"{r['table']:<20} {r['kind']:<12} {r['rows']:>9,} {r['mb']:>7.2f}")
    lines.append("-" * 51)
    lines.append(f"{'total':<20} {'':<12} {total_rows:>9,} {total_mb:>7.2f}")
    return "\n".join(lines)
