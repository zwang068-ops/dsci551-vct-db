# VCT Match Database: DSCI 551 Course Project

Zion Wang. A MySQL database of professional VALORANT (VCT) match data
scraped from vlr.gg, with a query workload, a Streamlit interface, and five
physical-design experiments measured with `EXPLAIN ANALYZE`.

Built and measured on **MySQL 26.10**, also tested on 8.0.46. Needs MySQL
8.0.18 or newer (for `EXPLAIN ANALYZE`) and Python 3.10 or newer.

---

## What's in the database

775 series (1,966 maps, 41,728 rounds, 58,120 player-stat rows) from 18
events, played between April 2024 and October 2026:

| Year | Events (vlr.gg event id) | Series |
|---|---|---:|
| 2024 | Americas Stage 1 (2004) | 38 |
| 2025 | Stage 2: Pacific (2500), Americas (2501), EMEA (2498) | 129 |
| 2025 | Valorant Champions (2283) | 34 |
| 2026 | Kickoff: Americas (2682), Pacific (2683), EMEA (2684), China (2685) | 120 |
| 2026 | Stage 1: Pacific (2775), Americas (2860), EMEA (2863), China (2864) | 174 |
| 2026 | Stage 2: Pacific (2776), EMEA (2976), Americas (2977), China (2978) | 246 |
| 2026 | Valorant Champions (2766) | 34 |

`results/summary.md` and the app's Overview give exact row counts and sizes
for all twelve tables.

---

## Run it

Everything parsed from vlr.gg is already in `data/`, so the database can be
built without scraping anything.

```bash
cd vct-db
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt

# credentials come from the environment, never the repo
export VCT_DB_USER=root
export VCT_DB_PASSWORD='your-password'
# optional: VCT_DB_HOST VCT_DB_PORT VCT_DB_NAME (default database: vct)

python -m src.load                     # creates the `vct` database and loads data/
python -m src.experiments --run all    # the five experiments, writes results/
streamlit run src/app.py               # the interface
```

`python -m src.load` drops and recreates the `vct` database each time.

### Rebuilding the data from scratch

```bash
# 1. fetch: one request every 2 seconds, cached in cache/, never refetched
python -m src.vlr_fetch --event 2004 --event 2498 --event 2500 --event 2501 \
  --event 2283 --event 2682 --event 2683 --event 2684 --event 2685 \
  --event 2775 --event 2860 --event 2863 --event 2864 --event 2776 \
  --event 2976 --event 2977 --event 2978 --event 2766

# 2. parse cache/ into data/*.csv (no network, safe to rerun)
python -m src.build_csv
```

The fetch is 811 pages (775 matches plus event listings), about 27 minutes at
one request every two seconds. Stopping and restarting costs nothing because
cached pages are skipped. The cache itself (about 240 MB of vlr.gg HTML) is
not included here. vlr.gg pages can change after the fact, so a fresh scrape
may not match `data/` exactly. Rebuilding from the original cache does: it
reproduces every CSV in `data/` byte for byte.

---

## Layout

```
schema.sql              12 tables; only primary keys, 3 unique constraints and foreign-key indexes
src/vlr_fetch.py        stage 1: throttled, resumable HTML cache
src/vlr_parse.py        stage 2a: HTML -> records (the vlr.gg page structure is documented in the docstring)
src/build_csv.py        stage 2b: cache -> one CSV per table, range checks, cleaning report
src/reference.py        seeded agent and map lists
src/db.py               connection settings from environment variables
src/load.py             schema + CSV load in foreign-key order, then the table inventory
src/inventory.py        exact row counts and sizes in one fixed table order; full-page statistics
src/queries.py          the workload: Q1-Q9, plus Q7CORE (Q7 without its six name joins)
src/experiments.py      the five index experiments: EXPLAIN, EXPLAIN ANALYZE, timing, results/summary.md
src/app.py              Streamlit interface (Overview, 6 query views with a live plan panel, Experiments)
demo_extra.sql          8 more questions outside the workload, for ad-hoc demos
data/                   the parsed dataset (12 CSVs) and data/cleaning_report.json
results/                every experiment number the report quotes
tests/fixtures/         one real match page, used to check the parser
tests/smoke_sqlite.py   offline check that every query runs and returns rows
```

---

## The schema in one paragraph

An `event` holds `series`; a series holds `game` rows (one per map) and
`veto_action` rows (the ordered draft); a game fans out into `round`,
`game_half`, `player_game_stat` and `player_game_agent`. `team` and `player`
are the competitors, `map` and `agent` are reference tables.

`player_game_stat` is the fact table. Its primary key is
`(game_id, player_id, side)`, where side is `all`, `attack` or `defense`, so
one map produces three rows per player. That keeps the table narrow instead
of carrying 36 statistic columns, turns "attack only" into one predicate, and
triples the row count, which is what makes the index experiments measurable.
`team_id` is stored on each stat row because rosters change: a player's team
on a 2025 map is not necessarily their team now.

---

## Physical-design experiments

```bash
python -m src.experiments --run all            # all five, plus results/summary.md
python -m src.experiments --run order_vs_filter
python -m src.experiments --list
python -m src.experiments --report             # re-print from results/*.json, no rerun
```

| Key | Query | Designs compared |
|---|---|---|
| `order_vs_filter` | Q7CORE | no index, (rating), (side, rating), (rating, side) |
| `covering` | Q2 | foreign-key index only, covering (player_id, side, acs, rating) |
| `join_shape` | Q9 | no extra index, (agent_id) on the bridge, (patch) on series |
| `join_masking` | Q7 | no index, (side, rating), with all six joins present |
| `low_selectivity` | Q7CORE | no index, (side) alone |

For each design the harness drops every `ix_*` index, creates that design's
indexes, runs `ANALYZE TABLE`, captures `EXPLAIN`, `EXPLAIN FORMAT=TREE` and
`EXPLAIN ANALYZE`, then times the query.

What makes a rerun give the same answer:

- **Full-page statistics.** Every table is set to `STATS_SAMPLE_PAGES=1000`,
  which covers every page (the largest table is about 420). With MySQL's
  default 20-page sample, two runs on MySQL 26.10 estimated the 58,120-row
  fact table at 56,750 and 61,471 rows, and the cost of the same table scan
  moved from 5,779 to 6,251. With full sampling the estimate is exact and the
  costs are identical every run. The report states whether they held.
- **Rounds.** Each experiment runs 3 rounds (`--rounds`) of 11 executions
  (`--repeat`). A round builds each design in turn, so drift on the machine is
  spread across designs instead of landing on whichever ran last.
- **Spread, not just a median.** The first execution in each round is
  reported as `first ms`. The other 30 give the median and the middle half
  (25th to 75th percentile). If two designs' middle halves overlap, the
  report calls it a tie.
- **One physical layout.** Every table is rebuilt at the end of a load and
  before and after each experiment. Loading row by row leaves pages
  part-empty, and index builds and drops leave space allocated, so without
  this the same data measured a different size depending on what ran first,
  and the first design of an experiment could scan a looser table than the
  last.
- **Foreign-key indexes put back.** An index that starts with a foreign key's
  column makes InnoDB drop the key's own index and use the new one. The
  harness recreates the key's index before dropping the experiment index, so
  every design starts from exactly the schema in `schema.sql`.

Each experiment prints, in this order: the question, each design with what I
expected, a **plan** table (index used, main access path, explicit sort, temporary
table, estimated cost, rows fetched), a **time** table (first run, median, middle
half, change against design #1), a plain-language reading, then every full
`EXPLAIN ANALYZE` tree.

---

## Where every number comes from

| Number | Where to read it | Produced by |
|---|---|---|
| Rows and MB per table | `results/summary.md` section 1, app Overview | `src/inventory.py` (exact `COUNT(*)`) |
| Values checked and set to NULL in cleaning | `data/cleaning_report.json`, `results/summary.md` section 2, app Overview | `python -m src.build_csv` |
| Plan, cost and timing for each design | `results/summary.md` section 3, `results/<key>.txt`, app Experiments view | `python -m src.experiments --run all` |
| Raw timings and full plans | `results/<key>.json` | same |

The terminal, the app and the summary all read the same JSON through
`experiments.summarise()`, so they cannot disagree. Row counts never come from
`information_schema.TABLE_ROWS`, which is a sampled estimate: it read 86,688
for the fact table on MySQL 26.10.

---

## Data quality

- All 775 match pages parsed, none failed.
- Every numeric value is checked against the range its column can hold:
  641,318 values, of which 10 were impossible (4 ACS, 4 ADR, 1 kills, 1 first
  deaths, including a negative first-death count). Those are stored as NULL
  and counted, not clamped into range.
- Half scores are read by CSS class, not position: vlr.gg renders the left
  team attack-then-defense and the right team the reverse, so reading by
  position silently swaps one team's halves.
- The draft string names teams by vlr.gg abbreviation ("EG ban Lotus").
  The first version of the parser matched those against full team names and
  left the team unknown on 59% of draft actions. Matching on the abbreviation
  fixed it: every ban and pick now has a team, and only the leftover decider
  map has none, by design.
- `tests/fixtures/match_314642.html` is a real match page. Parsing it yields
  3 maps, 62 rounds, 12 half records, 30 player-agent rows and 90 stat rows,
  and spot values match the live page (aspas on Breeze: rating
  1.68/1.17/1.98, ACS 283/194/336, 23/8/0).
- `tests/smoke_sqlite.py` loads `data/` into SQLite, translates every workload
  query with sqlglot and runs it. All return rows on the full dataset.

## Known limitations

- Event `region`, `tier`, `start_date` and `end_date`, and team `region`, are
  NULL. Only match pages are scraped; filling them means also fetching event
  pages, or the Liquipedia fallback in the proposal.
- `round` is a MySQL keyword. It is non-reserved, so it works, but it is
  backticked throughout. `game_round` would be a cleaner name.
- Agents and maps are seeded in `src/reference.py`. A name the build has
  never seen is still loaded, with role `Duelist` as a placeholder, and the
  build prints it so the list can be updated.
- `player_game_agent` allows several agents per player per map, but Valorant
  locks the agent for the map, so in practice it is always one.
- `tests/smoke_sqlite.py` checks query logic only. Index choice, join
  algorithms and `EXPLAIN ANALYZE` are MySQL-specific and need the real server.
