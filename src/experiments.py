"""
Physical-design experiment harness.

Runs a query under a set of alternative index designs, captures EXPLAIN and
EXPLAIN ANALYZE for each, and times it.

How a run is made repeatable
----------------------------
* Optimizer statistics are built from every page of every table
  (see inventory.stabilise_stats). With MySQL's default 20-page sample, two
  runs on MySQL 26.10 estimated the 58,120-row fact table at 56,750 and
  61,471 rows, and plan costs moved with the estimate. Full sampling makes
  the estimate exactly 58,120 and the costs identical on every run.
* Every table is rebuilt before and after each experiment (inventory.rebuild),
  so each one starts from the same compact layout whatever ran before it.
* Each experiment runs in several rounds. A round builds each design in turn
  and times it, so slow drift on the machine is spread across every design
  instead of landing on whichever ran last.
* In each round the first execution is reported separately ("first ms") and
  the rest are pooled. The report gives the median and the middle half
  (25th to 75th percentile). Two designs whose middle halves overlap are a
  tie, and the report says so instead of leaving it to the eye.

Output
------
    python -m src.experiments --list
    python -m src.experiments --run order_vs_filter
    python -m src.experiments --run all            # also writes results/summary.md
    python -m src.experiments --report             # re-print from results/*.json

Every run writes results/<key>.json (all raw numbers and full plans) and
results/<key>.txt (exactly what was printed).
"""

from __future__ import annotations

import argparse
import datetime as dt
import io
import json
import re
import statistics
import sys
import time
from contextlib import redirect_stdout
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

import db  # noqa: E402
import inventory  # noqa: E402
import queries  # noqa: E402

RESULTS = ROOT / "results"
CLEANING = ROOT / "data" / "cleaning_report.json"


@dataclass
class Design:
    """One physical design: a name plus the indexes it creates."""
    name: str
    indexes: list[str] = field(default_factory=list)   # CREATE INDEX statements
    hypothesis: str = ""


@dataclass
class Experiment:
    key: str
    title: str
    query_key: str
    designs: list[Design]
    params: tuple | None = None
    question: str = ""


# Every index these experiments create lives on player_game_stat unless the
# statement says otherwise, and all of them are dropped between designs.
EXPERIMENTS: dict[str, Experiment] = {
    "order_vs_filter": Experiment(
        key="order_vs_filter",
        title="Filter versus ordering, isolated on the fact table",
        query_key="Q7CORE",
        question="Q7 filters on side and orders by rating with a LIMIT. The "
                 "filter and the sort want different indexes. Which does MySQL "
                 "serve, and does composite column order change the answer?",
        designs=[
            Design("no index", [],
                   "Full scan plus an explicit sort."),
            Design("INDEX(rating)",
                   ["CREATE INDEX ix_pgs_rating ON player_game_stat (rating)"],
                   "Ordering can come from the index, but side is a residual "
                   "filter so it may read far more than 20 rows."),
            Design("INDEX(side, rating)",
                   ["CREATE INDEX ix_pgs_side_rating ON player_game_stat (side, rating)"],
                   "Leading column has only 3 values, but once side is fixed "
                   "the index is already in rating order, so no sort at all."),
            Design("INDEX(rating, side)",
                   ["CREATE INDEX ix_pgs_rating_side ON player_game_stat (rating, side)"],
                   "Ordering first, filter as a residual. Expected to be worse "
                   "than (side, rating) for this query."),
        ],
    ),
    "covering": Experiment(
        key="covering",
        title="Covering index versus lookup",
        query_key="Q2",
        question="Q2 is a point lookup on one player. Does eliminating the "
                 "table access with a covering index actually show up in the timing?",
        designs=[
            # NOTE: there is no index-free baseline available here. The
            # fk_pgs_player constraint already forces an index on player_id,
            # so "add an index on player_id" is not a design the schema can
            # even express. That constraint-supplied index IS the baseline.
            Design("FK index only (constraint-supplied)", [],
                   "The foreign key on player_id already indexes it. The index "
                   "finds the rows, then one lookup per row fetches the stats."),
            Design("INDEX(player_id, side, acs, rating)",
                   ["CREATE INDEX ix_pgs_cover ON player_game_stat "
                    "(player_id, side, acs, rating)"],
                   "Should report a covering index: every column the query "
                   "reads is in the index, so the table is never touched."),
        ],
    ),
    "join_shape": Experiment(
        key="join_shape",
        title="Join order and algorithm across a 3-order-of-magnitude size range",
        query_key="Q9",
        question="Q9 joins a ~30-row reference table to the bridge table to game "
                 "to series. Which table does MySQL drive from, and does it pick "
                 "a hash join or nested loop with index lookup?",
        designs=[
            Design("no extra index", [],
                   "Only primary keys and the FK indexes."),
            Design("INDEX(agent_id) on bridge",
                   ["CREATE INDEX ix_pga_agent ON player_game_agent (agent_id)"],
                   "Gives a nested-loop path driven from the agent table."),
            Design("INDEX(patch) on series",
                   ["CREATE INDEX ix_series_patch ON series (patch)"],
                   "Helps the GROUP BY on patch, maybe supplying order."),
        ],
    ),
    "join_masking": Experiment(
        key="join_masking",
        title="Do the dimension joins mask the index decision?",
        query_key="Q7",
        question="Q7 is Q7CORE plus six joins that only attach names. Does the "
                 "index that wins on the isolated query still make a "
                 "difference once those joins are part of the plan?",
        designs=[
            Design("no index", [], "Baseline, with the joins present."),
            Design("INDEX(side, rating)",
                   ["CREATE INDEX ix_pgs_side_rating ON player_game_stat (side, rating)"],
                   "The index that wins on the isolated query. Expected to "
                   "matter far less, or not at all, once six joins dominate."),
        ],
    ),
    "low_selectivity": Experiment(
        key="low_selectivity",
        title="A low-selectivity index: does the optimizer refuse it?",
        query_key="Q7CORE",
        question="side has three values, so an index on side alone matches a "
                 "third of the table. Does MySQL use it or scan instead, and is "
                 "its choice the faster one?",
        designs=[
            Design("no index", [], "Baseline."),
            Design("INDEX(side)",
                   ["CREATE INDEX ix_pgs_side ON player_game_stat (side)"],
                   "Expected to be ignored: one third of the table is not worth "
                   "an index lookup per row."),
        ],
    ),
}


def _index_columns(cur, table: str, index: str) -> list[str]:
    cur.execute("""
        SELECT column_name FROM information_schema.statistics
        WHERE table_schema = %s AND table_name = %s AND index_name = %s
        ORDER BY seq_in_index
    """, (db.DATABASE, table, index))
    return [r[0] for r in cur.fetchall()]


def _restore_fk_index(cur, table: str, index: str) -> bool:
    """
    Give a foreign key back its own index so an experiment index can go.

    When an experiment creates an index whose leading columns are a foreign
    key's columns, InnoDB quietly drops the index it made for that key and
    leans on the new one instead. The new one then cannot be dropped
    (error 1553). Recreating the key's own index, under the constraint's
    name as schema.sql originally produced it, returns the table to its
    starting state exactly.
    """
    cols = _index_columns(cur, table, index)
    cur.execute("""
        SELECT constraint_name, GROUP_CONCAT(column_name ORDER BY ordinal_position)
        FROM information_schema.key_column_usage
        WHERE table_schema = %s AND table_name = %s
          AND referenced_table_name IS NOT NULL
        GROUP BY constraint_name
    """, (db.DATABASE, table))
    restored = False
    for name, fk_cols in cur.fetchall():
        fk = fk_cols.split(",")
        if cols[:len(fk)] == fk and not _index_columns(cur, table, name):
            collist = ", ".join(f"`{c}`" for c in fk)
            cur.execute(f"CREATE INDEX `{name}` ON `{table}` ({collist})")
            restored = True
    return restored


def _drop_all_experiment_indexes(cur) -> list[str]:
    """
    Drop every ix_* index so each design starts from schema.sql's state.
    Returns the foreign-key indexes that had to be put back on the way.
    """
    cur.execute("""
        SELECT DISTINCT table_name, index_name
        FROM information_schema.statistics
        WHERE table_schema = %s AND index_name LIKE 'ix_%%'
    """, (db.DATABASE,))
    restored: list[str] = []
    for table, index in cur.fetchall():
        try:
            cur.execute(f"DROP INDEX `{index}` ON `{table}`")
        except Exception as exc:  # noqa: BLE001
            if "1553" not in str(exc):
                raise
            if not _restore_fk_index(cur, table, index):
                raise
            restored.append(f"{table}.{index}")
            cur.execute(f"DROP INDEX `{index}` ON `{table}`")
    return restored


# ---------------------------------------------------------------- measuring

def _time_once(cur, sql: str, params: tuple) -> tuple[float, int]:
    t0 = time.perf_counter()
    cur.execute(sql, params)
    rows = cur.fetchall()
    return (time.perf_counter() - t0) * 1000.0, len(rows)


def run_experiment(exp: Experiment, rounds: int = 3, repeat: int = 11) -> dict:
    q = queries.get(exp.query_key)
    params = exp.params if exp.params is not None else q.params

    conn = db.connect(autocommit=True)
    cur = conn.cursor()
    out = {
        "experiment": exp.key,
        "title": exp.title,
        "question": exp.question,
        "query": exp.query_key,
        "application_question": q.question,
        "sql": q.sql.strip(),
        "params": list(params),
        "server": db.server_version(),
        "run_at": dt.datetime.now().isoformat(timespec="seconds"),
        "rounds": rounds,
        "repeat": repeat,
        "stats_sample_pages": inventory.STATS_SAMPLE_PAGES,
        "designs": [],
    }
    per = [{"design": d.name, "hypothesis": d.hypothesis, "indexes": d.indexes,
            "first_ms": [], "warm_ms": [], "est_cost_by_round": [],
            "fk_indexes_restored": []} for d in exp.designs]

    try:
        inventory.rebuild(cur)
        inventory.stabilise_stats(cur)
        for r in range(rounds):
            for design, rec in zip(exp.designs, per):
                stuck = _drop_all_experiment_indexes(cur)
                for stmt in design.indexes:
                    cur.execute(stmt)
                inventory.analyze(cur)

                cur.execute("EXPLAIN FORMAT=TREE " + q.sql, params)
                tree = "\n".join(row[0] for row in cur.fetchall())
                rec["est_cost_by_round"].append(estimated_cost(tree))

                if r == 0:
                    rec["fk_indexes_restored"] = stuck
                    rec["explain_tree"] = tree
                    cur.execute("EXPLAIN " + q.sql, params)
                    cols = [c[0] for c in cur.description]
                    rec["explain_rows"] = [
                        {k: (str(v) if v is not None else None) for k, v in zip(cols, row)}
                        for row in cur.fetchall()
                    ]
                    cur.execute("EXPLAIN ANALYZE " + q.sql, params)
                    rec["explain_analyze"] = "\n".join(row[0] for row in cur.fetchall())

                ms, n = _time_once(cur, q.sql, params)
                rec["first_ms"].append(round(ms, 3))
                rec["rows_returned"] = n
                for _ in range(max(repeat - 1, 1)):
                    ms, _n = _time_once(cur, q.sql, params)
                    rec["warm_ms"].append(round(ms, 3))
        _drop_all_experiment_indexes(cur)
        inventory.rebuild(cur)
    finally:
        conn.close()

    out["designs"] = per
    return out


# ---------------------------------------------------------------- reading plans

_COST = re.compile(r"\(cost=([\d.]+)")
_ACTUAL = re.compile(r"actual time=[\d.e+-]+\.\.[\d.e+-]+ rows=([\d.e+]+) loops=(\d+)")
_ACCESS = re.compile(
    r"-> ((?:Single-row )?(?:Covering )?(?:index )?(?:Table scan|Index range scan|"
    r"Index lookup|Index scan|index lookup|index range scan|index scan))"
    r" on (\w+)(?: using (\w+))?(.*)$", re.IGNORECASE)


def estimated_cost(tree: str) -> float | None:
    """The optimizer's cost at the highest plan step that reports one."""
    m = _COST.search(tree or "")
    return float(m.group(1)) if m else None


def access_nodes(analyzed: str) -> list[dict]:
    """Every place the plan touches a table or index, with rows actually read."""
    out = []
    for line in (analyzed or "").splitlines():
        m = _ACCESS.search(line)
        if not m or m.group(2).startswith("<"):
            continue
        a = _ACTUAL.search(line)
        rows = float(a.group(1)) * int(a.group(2)) if a else 0.0
        out.append({
            "type": m.group(1),
            "alias": m.group(2),
            "index": m.group(3),
            "reverse": "(reverse)" in line,
            "rows_read": rows,
        })
    return out


def join_shape(analyzed: str) -> str:
    """How the plan joins: algorithm counts, and the driving table for nested loops."""
    lines = (analyzed or "").splitlines()
    nested = sum(1 for line in lines if "Nested loop" in line)
    hashed = sum(1 for line in lines if "hash join" in line.lower())
    if not nested and not hashed:
        return ""
    parts = []
    if nested:
        parts.append(f"{nested} nested-loop")
    parts.append(f"{hashed} hash" if hashed else "no hash join")
    shape = ", ".join(parts)
    nodes = access_nodes(analyzed)
    if nodes and not hashed:
        first = nodes[0]
        via = f" via {first['index']}" if first["index"] else ""
        shape += f"; driven from {first['alias']} ({first['type'].lower()}{via})"
    return shape


def _pct(data: list[float], q: float) -> float:
    if len(data) == 1:
        return data[0]
    qs = statistics.quantiles(data, n=4, method="inclusive")
    return {0.25: qs[0], 0.5: qs[1], 0.75: qs[2]}[q]


def summarise(result: dict) -> dict:
    """
    Everything the report prints, as plain rows. Used by the terminal report,
    results/summary.md and the app, so all three show the same numbers.
    """
    designs = []
    for i, d in enumerate(result["designs"], start=1):
        # results written by the older harness kept one flat list per design
        if "warm_ms" in d:
            warm, first = d["warm_ms"], d["first_ms"]
        else:
            allms = d["timing"]["all_ms"]
            warm, first = allms[1:] or allms, allms[:1]
        analyzed = d.get("explain_analyze", "")
        nodes = access_nodes(analyzed)
        main = max(nodes, key=lambda n: n["rows_read"]) if nodes else None
        indexes = []
        for n in nodes:
            if n["index"] and n["index"] not in indexes:
                indexes.append(n["index"])
        costs = d.get("est_cost_by_round") or [estimated_cost(d.get("explain_tree", ""))]
        designs.append({
            "n": i,
            "design": d["design"],
            "hypothesis": d.get("hypothesis", ""),
            "index_used": ", ".join(indexes) or "(none)",
            "main_access": (
                f"{main['type']} on {main['alias']}" + (" (reverse)" if main["reverse"] else "")
            ) if main else "",
            "sort": "Sort:" in analyzed or "filesort" in analyzed.lower(),
            "temp_table": "temporary" in analyzed,
            "est_cost": costs[0],
            "est_cost_stable": len(set(costs)) <= 1,
            "rows_read": int(round(sum(n["rows_read"] for n in nodes))),
            "first_ms": statistics.median(first) if first else None,
            "median_ms": statistics.median(warm),
            "p25_ms": _pct(warm, 0.25),
            "p75_ms": _pct(warm, 0.75),
            "samples": len(warm),
            "explain_analyze": analyzed,
        })

    base = designs[0]
    for d in designs:
        d["vs_base_pct"] = (d["median_ms"] - base["median_ms"]) / base["median_ms"] * 100

    reading = []
    fastest = min(designs, key=lambda d: d["median_ms"])
    reading.append(f"Fastest: #{fastest['n']} {fastest['design']}, "
                   f"median {fastest['median_ms']:.2f} ms.")
    ties = [d for d in designs if d is not fastest
            and d["p25_ms"] <= fastest["p75_ms"] and fastest["p25_ms"] <= d["p75_ms"]]
    if ties:
        reading.append("Within noise of it (middle halves overlap): "
                       + ", ".join(f"#{d['n']} {d['design']}" for d in ties) + ".")
    else:
        reading.append("No other design overlaps it, so the gap is real, not noise.")
    for d in designs[1:]:
        if round(abs(d["vs_base_pct"])) == 0:
            change = "no change"
        else:
            word = "faster" if d["vs_base_pct"] < 0 else "slower"
            change = f"{abs(d['vs_base_pct']):.0f}% {word}"
        reading.append(f"#{d['n']} vs #1: {change} "
                       f"({base['median_ms']:.2f} -> {d['median_ms']:.2f} ms).")
    for d in designs[1:]:
        if d["temp_table"] != base["temp_table"]:
            has, lacks = (d, base) if d["temp_table"] else (base, d)
            reading.append(f"#{has['n']} builds a temporary table that "
                           f"#{lacks['n']} does not need.")

    shapes = {d["n"]: join_shape(d["explain_analyze"]) for d in designs}
    if any(shape for shape in shapes.values()):
        if len(set(shapes.values())) == 1:
            reading.append(f"Joins, the same in every design: {shapes[1]}.")
        else:
            for n, shape in shapes.items():
                reading.append(f"Joins in #{n}: {shape or 'none'}.")

    costed = [d for d in designs if d["est_cost"] is not None]
    if len(costed) == len(designs) and len({d["est_cost"] for d in designs}) == 1:
        reading.append(
            f"The optimizer gives every design the same cost ({designs[0]['est_cost']:g}), "
            "so its estimate cannot separate them. Only the clock does.")
    elif len(costed) == len(designs):
        cheapest = min(designs, key=lambda d: d["est_cost"])
        reading.append(
            f"Optimizer's cheapest estimate: #{cheapest['n']} {cheapest['design']} "
            f"(cost {cheapest['est_cost']:g}). "
            + ("It agrees with the clock." if cheapest is fastest else
               "The clock calls it a tie with the fastest." if cheapest in ties else
               f"The clock disagrees: it measured "
               f"{cheapest['median_ms']:.2f} ms against {fastest['median_ms']:.2f} ms.")
        )
    if not all(d["est_cost_stable"] for d in designs):
        reading.append("Warning: a cost estimate changed between rounds.")
    elif result.get("rounds", 1) == 2:
        reading.append("Cost estimates were identical in both rounds.")
    elif result.get("rounds", 1) > 2:
        reading.append(f"Cost estimates were identical in all {result['rounds']} rounds.")

    return {"designs": designs, "reading": reading}


# ---------------------------------------------------------------- formatting

def text_table(headers: list[str], rows: list[list], right: set[int]) -> str:
    cells = [[str(c) for c in r] for r in rows]
    widths = [max(len(h), *(len(r[i]) for r in cells)) for i, h in enumerate(headers)]

    def line(vals):
        return "  ".join(v.rjust(w) if i in right else v.ljust(w)
                         for i, (v, w) in enumerate(zip(vals, widths))).rstrip()
    return "\n".join([line(headers), "  ".join("-" * w for w in widths)]
                     + [line(r) for r in cells])


def md_table(headers: list[str], rows: list[list], right: set[int]) -> str:
    sep = ["---:" if i in right else "---" for i in range(len(headers))]
    out = ["| " + " | ".join(headers) + " |", "| " + " | ".join(sep) + " |"]
    out += ["| " + " | ".join(str(c) for c in r) + " |" for r in rows]
    return "\n".join(out)


PLAN_HEAD = ["#", "design", "index used", "main access path", "sort?",
             "temp table?", "est. cost", "rows fetched"]
PLAN_RIGHT = {0, 6, 7}
TIME_HEAD = ["#", "design", "first ms", "median ms", "middle half", "vs #1"]
TIME_RIGHT = {0, 2, 3, 4, 5}


LEGEND_MD = [
    "**sort?** YES means MySQL sorted the rows itself; no, with an index, means "
    "the index already supplied the order.",
    "**temp table?** YES means MySQL built a temporary table (here, for a "
    "GROUP BY) instead of aggregating the rows as they stream in.",
    "**est. cost** is the optimizer's own estimate, in its internal units, read "
    "from the highest step of the EXPLAIN plan that carries one (a final LIMIT "
    "or aggregate often carries none). Lower means it expects less work. "
    "Compare it between designs of one experiment, not across experiments.",
    "**rows fetched** is how many rows the table and index access steps handed "
    "to the rest of the plan (EXPLAIN ANALYZE actual rows x loops). With a "
    "LIMIT, an index scan can stop after 20.",
    "**first ms** is the first run after each design is built; **median ms** and "
    "the **middle half** (25th to 75th percentile) come from the other runs. "
    "Two designs whose middle halves overlap are a tie.",
]
LEGEND = ["How to read the tables:"] + [
    "  - " + line.replace("**", "") for line in LEGEND_MD]


def plan_rows(s: dict) -> list[list]:
    return [[d["n"], d["design"], d["index_used"], d["main_access"] or "-",
             "YES" if d["sort"] else "no",
             "YES" if d["temp_table"] else "no",
             f"{d['est_cost']:g}" if d["est_cost"] is not None else "-",
             f"{d['rows_read']:,}"] for d in s["designs"]]


def time_rows(s: dict) -> list[list]:
    return [[d["n"], d["design"],
             f"{d['first_ms']:.2f}" if d["first_ms"] is not None else "-",
             f"{d['median_ms']:.2f}",
             f"{d['p25_ms']:.2f}-{d['p75_ms']:.2f}",
             "baseline" if d["n"] == 1 else f"{d['vs_base_pct']:+.0f}%"]
            for d in s["designs"]]


def print_report(result: dict, position: str = "") -> None:
    s = summarise(result)
    print("=" * 78)
    print(f"{position}{result['experiment']}: {result['title']}")
    print(f"MySQL {result['server']}   run {result.get('run_at', '?')}   "
          f"{result.get('rounds', 1)} rounds x {result.get('repeat', len(result['designs'][0].get('timing', {}).get('all_ms', [])))} runs")
    print()
    print("Question:", result["question"])
    print(f"Query:    {result['query']} {tuple(result['params'])} - {result['application_question']}")
    print()
    print("Designs and what I expected:")
    for d in s["designs"]:
        print(f"  #{d['n']} {d['design']}: {d['hypothesis']}")
    print()
    print("PLAN (EXPLAIN ANALYZE)")
    print(text_table(PLAN_HEAD, plan_rows(s), PLAN_RIGHT))
    print()
    n = s["designs"][0]["samples"]
    print(f"TIME (ms; median and middle half of {n} runs per design)")
    print(text_table(TIME_HEAD, time_rows(s), TIME_RIGHT))
    print()
    print("READING IT")
    for line in s["reading"]:
        print(f"  - {line}")
    print()
    for line in LEGEND:
        print(line)
    print()
    print("FULL PLANS")
    for d in s["designs"]:
        print(f"--- #{d['n']} {d['design']} ---")
        for line in d["explain_analyze"].splitlines():
            print(f"  {line.rstrip()}")
        print()


def write_summary(results: list[dict], dest: Path) -> None:
    """results/summary.md: every number the report quotes, in report order."""
    first = results[0]
    md = ["# Results summary", "",
          f"MySQL {first['server']}. Generated {dt.datetime.now().isoformat(timespec='seconds')}.",
          f"Each design: {first.get('rounds', 1)} rounds of {first.get('repeat', '?')} runs; "
          f"optimizer statistics sampled from {first.get('stats_sample_pages', '?')} pages "
          "(every page of every table).", ""]

    try:
        conn = db.connect()
        try:
            inv = inventory.inventory(conn.cursor(), db.DATABASE)
        finally:
            conn.close()
        md += ["## 1. Database", "",
               md_table(["table", "kind", "rows (COUNT(*))", "MB"],
                        [[r["table"], r["kind"], f"{r['rows']:,}", f"{r['mb']:.2f}"] for r in inv]
                        + [["**total**", "", f"**{sum(r['rows'] for r in inv):,}**",
                            f"**{sum(r['mb'] for r in inv):.2f}**"]],
                        {2, 3}), ""]
    except Exception as exc:  # noqa: BLE001
        md += ["## 1. Database", "", f"(not available: {exc})", ""]

    md += ["## 2. Cleaning", ""]
    if CLEANING.exists():
        c = json.loads(CLEANING.read_text())
        rows = [[t, col, n] for t, cols in c["nulled"].items() for col, n in sorted(cols.items())]
        md += [f"{c['values_checked']:,} numeric values checked against their column's range; "
               f"{c['total_nulled']} set to NULL.", ""]
        if rows:
            md += [md_table(["table", "column", "values set to NULL"], rows, {2}), ""]
    else:
        md += ["(run `python -m src.build_csv` to produce data/cleaning_report.json)", ""]

    md += ["## 3. Experiments", "", "How to read the tables:", ""]
    md += [f"- {line}" for line in LEGEND_MD]
    md += [""]
    for i, r in enumerate(results, start=1):
        s = summarise(r)
        md += [f"### 3.{i} {r['experiment']}: {r['title']}", "",
               f"Query {r['query']} {tuple(r['params'])}. {r['question']}", "",
               "**Plan**", "", md_table(PLAN_HEAD, plan_rows(s), PLAN_RIGHT), "",
               f"**Time** (ms; median and middle half of {s['designs'][0]['samples']} runs)", "",
               md_table(TIME_HEAD, time_rows(s), TIME_RIGHT), ""]
        md += [f"- {line}" for line in s["reading"]]
        md += ["", f"Full plans: `results/{r['experiment']}.txt`", ""]
    dest.write_text("\n".join(md))


# ---------------------------------------------------------------- entry point

def _emit(res: dict, out_dir: Path, position: str) -> str:
    buf = io.StringIO()
    with redirect_stdout(buf):
        print_report(res, position)
    text = buf.getvalue()
    print(text, end="")
    (out_dir / f"{res['experiment']}.txt").write_text(text)
    return text


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--list", action="store_true")
    ap.add_argument("--run", default=None, help="experiment key, or 'all'")
    ap.add_argument("--report", action="store_true",
                    help="re-print every experiment from results/*.json without running")
    ap.add_argument("--rounds", type=int, default=3)
    ap.add_argument("--repeat", type=int, default=11)
    ap.add_argument("--out", type=Path, default=RESULTS)
    args = ap.parse_args(argv)

    if args.report:
        found = [json.loads((args.out / f"{k}.json").read_text())
                 for k in EXPERIMENTS if (args.out / f"{k}.json").exists()]
        if not found:
            print(f"no results in {args.out}", file=sys.stderr)
            return 1
        texts = [_emit(res, args.out, f"[{i}/{len(found)}] ")
                 for i, res in enumerate(found, start=1)]
        (args.out / "all.txt").write_text("".join(texts))
        write_summary(found, args.out / "summary.md")
        print(f"summary written to {args.out / 'summary.md'}")
        return 0

    if args.list or not args.run:
        print("experiments:")
        for k, e in EXPERIMENTS.items():
            print(f"  {k:<18} {e.title}  (drives {e.query_key})")
        return 0

    keys = list(EXPERIMENTS) if args.run == "all" else [args.run]
    for k in keys:
        if k not in EXPERIMENTS:
            print(f"unknown experiment {k!r}", file=sys.stderr)
            return 2
    args.out.mkdir(parents=True, exist_ok=True)
    results, texts = [], []
    for i, k in enumerate(keys, start=1):
        res = run_experiment(EXPERIMENTS[k], rounds=args.rounds, repeat=args.repeat)
        (args.out / f"{k}.json").write_text(json.dumps(res, indent=2))
        texts.append(_emit(res, args.out, f"[{i}/{len(keys)}] " if len(keys) > 1 else ""))
        results.append(res)
    if args.run == "all":
        (args.out / "all.txt").write_text("".join(texts))
        write_summary(results, args.out / "summary.md")
        print(f"summary written to {args.out / 'summary.md'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
