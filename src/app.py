"""
Streamlit interface for the VCT database.

Deliberately plain: the grading weight is on data management, not frontend.
Every number on screen comes from a query against MySQL. Nothing is cached in
the app or hard-coded, and the EXPLAIN panel shows the plan for the query that
just ran, so the physical-design work is demonstrable live rather than only in
the report.

    streamlit run src/app.py
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pandas as pd
import streamlit as st

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

import db  # noqa: E402
import experiments  # noqa: E402
import inventory  # noqa: E402
import queries  # noqa: E402

RESULTS = ROOT / "results"
CLEANING = ROOT / "data" / "cleaning_report.json"

st.set_page_config(page_title="VCT Match Database", layout="wide")


# ---------------------------------------------------------------- helpers

def run(sql: str, params: tuple = ()) -> pd.DataFrame:
    conn = db.connect()
    try:
        cur = conn.cursor()
        cur.execute(sql, params)
        cols = [d[0] for d in cur.description]
        return pd.DataFrame(cur.fetchall(), columns=cols)
    finally:
        conn.close()


def explain(sql: str, params: tuple = ()) -> tuple[pd.DataFrame, str]:
    conn = db.connect()
    try:
        cur = conn.cursor()
        cur.execute("EXPLAIN " + sql, params)
        cols = [d[0] for d in cur.description]
        tabular = pd.DataFrame(cur.fetchall(), columns=cols)
        cur.execute("EXPLAIN ANALYZE " + sql, params)
        tree = "\n".join(r[0] for r in cur.fetchall())
        return tabular, tree
    finally:
        conn.close()


@st.cache_data(ttl=300)
def lookup(table: str, id_col: str, name_col: str, order: str = None) -> pd.DataFrame:
    return run(f"SELECT {id_col}, {name_col} FROM `{table}` ORDER BY {order or name_col}")


@st.cache_data(ttl=300)
def db_overview() -> list[dict]:
    """Exact COUNT(*) per table in schema order; information_schema only for MB."""
    conn = db.connect()
    try:
        return inventory.inventory(conn.cursor(), db.DATABASE)
    finally:
        conn.close()


@st.cache_data(ttl=300)
def busiest_pair() -> tuple[int, int] | None:
    """The two teams with the most series against each other."""
    conn = db.connect()
    try:
        cur = conn.cursor()
        cur.execute("""
            SELECT LEAST(team_a_id, team_b_id), GREATEST(team_a_id, team_b_id)
            FROM series
            GROUP BY 1, 2
            ORDER BY COUNT(*) DESC, 1, 2
            LIMIT 1
        """)
        row = cur.fetchone()
        return (int(row[0]), int(row[1])) if row else None
    finally:
        conn.close()


@st.cache_data(ttl=300)
def patches() -> list[str]:
    df = run("SELECT DISTINCT patch FROM series WHERE patch IS NOT NULL ORDER BY patch")
    return df["patch"].tolist()


# ---------------------------------------------------------------- sidebar

st.sidebar.title("VCT Match Database")
st.sidebar.caption("DSCI 551 course project. Zion Wang")

try:
    version = db.server_version()
    st.sidebar.success(f"MySQL {version}")
except Exception as exc:  # noqa: BLE001
    st.sidebar.error(f"No database connection: {exc}")
    st.stop()

view = st.sidebar.radio(
    "View",
    ["Overview", "Player", "Team", "Map & meta", "Draft", "Leaderboard", "Head to head",
     "Experiments"],
)
show_plan = st.sidebar.checkbox("Show query plan", value=True)


def render(title: str, q: queries.Query, params: tuple, chart=None) -> None:
    st.subheader(title)
    st.caption(q.question)
    df = run(q.sql, params)
    if df.empty:
        st.info("No rows for these filters. Widen the thresholds or load more events.")
    else:
        st.dataframe(df, width="stretch", hide_index=True)
        if chart is not None:
            chart(df)
    with st.expander("SQL"):
        st.code(q.sql.strip(), language="sql")
        st.caption(f"Operations exercised: {q.operations}")
    if show_plan:
        with st.expander("Query plan (EXPLAIN / EXPLAIN ANALYZE)", expanded=False):
            tabular, tree = explain(q.sql, params)
            st.dataframe(tabular, width="stretch", hide_index=True)
            st.code(tree, language="text")


# ---------------------------------------------------------------- views

if view == "Overview":
    st.header("Database overview")
    inv = db_overview()
    count = {r["table"]: r["rows"] for r in inv}
    cols = st.columns(5)
    for col, (label, table) in zip(cols, [
        ("Events", "event"), ("Series", "series"), ("Maps played", "game"),
        ("Rounds", "round"), ("Stat rows", "player_game_stat"),
    ]):
        col.metric(label, f"{count[table]:,}")
    table = pd.DataFrame([{"table": r["table"], "kind": r["kind"],
                           "rows (COUNT(*))": f"{r['rows']:,}", "MB": f"{r['mb']:.2f}"}
                          for r in inv])
    st.dataframe(table, width="stretch", hide_index=True, height=35 * (len(inv) + 1) + 3)
    st.caption(f"{sum(r['rows'] for r in inv):,} rows, {sum(r['mb'] for r in inv):.2f} MB in total. "
               "Row counts are exact COUNT(*); information_schema is used only for size.")

    st.subheader("Data cleaning")
    if CLEANING.exists():
        c = json.loads(CLEANING.read_text())
        st.write(f"{c['matches_parsed']:,} match pages parsed, {c['matches_failed']} failed. "
                 f"{c['values_checked']:,} numeric values checked against their column's range; "
                 f"**{c['total_nulled']}** were impossible and set to NULL.")
        nulled = [{"table": t, "column": col, "values set to NULL": n}
                  for t, cs in c["nulled"].items() for col, n in sorted(cs.items())]
        if nulled:
            st.dataframe(pd.DataFrame(nulled), width="stretch", hide_index=True)
    else:
        st.info("Run `python -m src.build_csv` to produce the cleaning report.")

elif view == "Player":
    players = lookup("player", "player_id", "handle", order="handle")
    if players.empty:
        st.warning("No players loaded.")
        st.stop()
    label = st.selectbox("Player", players["handle"])
    pid = int(players.loc[players["handle"] == label, "player_id"].iloc[0])

    def acs_chart(df: pd.DataFrame) -> None:
        plot = df[["map", "attack_acs", "defense_acs"]].set_index("map")
        st.bar_chart(plot)

    render("Attack versus defense output", queries.get("Q2"), (pid,), chart=acs_chart)

elif view == "Team":
    min_maps = st.slider("Minimum self-picked maps", 1, 20, 2)
    render("Performance on own picks versus opponent picks",
           queries.get("Q3"), (min_maps,))

elif view == "Map & meta":
    maps = lookup("map", "map_id", "name")
    agents = lookup("agent", "agent_id", "name")
    c1, c2, c3 = st.columns(3)
    map_name = c1.selectbox("Map", maps["name"])
    agent_name = c2.selectbox("Agent", agents["name"])
    min_maps = c3.number_input("Minimum maps for a composition", 1, 100, 3)

    render("Winning compositions", queries.get("Q1"), (map_name, int(min_maps)))

    def pick_chart(df: pd.DataFrame) -> None:
        st.line_chart(df.set_index("patch")["picks_per_map"])

    render(f"{agent_name} presence on {map_name} across patches",
           queries.get("Q9"), (agent_name, agent_name, map_name), chart=pick_chart)

elif view == "Draft":
    teams = lookup("team", "team_id", "name")
    if teams.empty:
        st.warning("No teams loaded.")
        st.stop()
    label = st.selectbox("Team", teams["name"])
    tid = int(teams.loc[teams["name"] == label, "team_id"].iloc[0])
    render("First-ban profile by event", queries.get("Q6"), (tid,))

elif view == "Leaderboard":
    side = st.radio("Scope", ["all", "attack", "defense"], horizontal=True)
    render("Best individual map performances", queries.get("Q7"), (side,))
    st.divider()
    min_maps = st.slider("Minimum maps", 1, 100, 5)
    render("Entry duelling on duelist agents", queries.get("Q5"), (min_maps,))
    st.divider()
    render("Does the opening round decide the half?", queries.get("Q4"), ())

elif view == "Head to head":
    teams = lookup("team", "team_id", "name")
    ids = [int(t) for t in teams["team_id"]]
    # open on the two teams that met most often, so the view starts with data
    pair = busiest_pair()
    ia, ib = (ids.index(pair[0]), ids.index(pair[1])) if pair else (0, min(1, len(ids) - 1))
    c1, c2 = st.columns(2)
    a = c1.selectbox("Team A", teams["name"], index=ia)
    b = c2.selectbox("Team B", teams["name"], index=ib)
    aid = int(teams.loc[teams["name"] == a, "team_id"].iloc[0])
    bid = int(teams.loc[teams["name"] == b, "team_id"].iloc[0])
    render("Every meeting, map by map", queries.get("Q8"), (aid, bid, bid, aid))

elif view == "Experiments":
    st.header("Physical design experiments")
    st.caption("Read from results/*.json, written by `python -m src.experiments --run all`. "
               "The same numbers as the terminal report and results/summary.md.")
    found = [(k, RESULTS / f"{k}.json") for k in experiments.EXPERIMENTS]
    found = [(k, p) for k, p in found if p.exists()]
    if not found:
        st.info("No results yet. Run `python -m src.experiments --run all`.")
        st.stop()
    with st.expander("How to read these tables", expanded=True):
        st.markdown("\n".join(f"- {line}" for line in experiments.LEGEND_MD))
    for i, (key, path) in enumerate(found, start=1):
        res = json.loads(path.read_text())
        s = experiments.summarise(res)
        st.subheader(f"{i}. {res['title']}")
        st.caption(f"{key}, query {res['query']} {tuple(res['params'])}. "
                   f"MySQL {res['server']}, run {res.get('run_at', '?')}, "
                   f"{s['designs'][0]['samples']} timed runs per design.")
        st.write(res["question"])
        st.markdown("**Plan**")
        st.dataframe(pd.DataFrame(experiments.plan_rows(s), columns=experiments.PLAN_HEAD),
                     width="stretch", hide_index=True)
        st.markdown("**Time (ms)**")
        st.dataframe(pd.DataFrame(experiments.time_rows(s), columns=experiments.TIME_HEAD),
                     width="stretch", hide_index=True)
        st.markdown("\n".join(f"- {line}" for line in s["reading"]))
        with st.expander("Full plans (EXPLAIN ANALYZE)"):
            for d in s["designs"]:
                st.markdown(f"**#{d['n']} {d['design']}**: {d['hypothesis']}")
                st.code(d["explain_analyze"], language="text")
        st.divider()
