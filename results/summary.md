# Results summary

MySQL 26.10.0. Generated 2026-12-10T19:50:30.
Each design: 3 rounds of 11 runs; optimizer statistics sampled from 1000 pages (every page of every table).

## 1. Database

| table | kind | rows (COUNT(*)) | MB |
| --- | --- | ---: | ---: |
| event | competition | 18 | 0.02 |
| series | competition | 775 | 0.14 |
| veto_action | competition | 5,376 | 0.36 |
| game | competition | 1,966 | 0.30 |
| game_half | competition | 7,864 | 0.39 |
| round | competition | 41,728 | 3.03 |
| player_game_stat | fact table | 58,120 | 6.55 |
| player_game_agent | bridge | 19,660 | 2.11 |
| team | competitor | 73 | 0.02 |
| player | competitor | 468 | 0.06 |
| map | reference | 13 | 0.03 |
| agent | reference | 29 | 0.03 |
| **total** |  | **136,090** | **13.04** |

## 2. Cleaning

641,318 numeric values checked against their column's range; 10 set to NULL.

| table | column | values set to NULL |
| --- | --- | ---: |
| player_game_stat | acs | 4 |
| player_game_stat | adr | 4 |
| player_game_stat | first_deaths | 1 |
| player_game_stat | kills | 1 |

## 3. Experiments

How to read the tables:

- **sort?** YES means MySQL sorted the rows itself; no, with an index, means the index already supplied the order.
- **temp table?** YES means MySQL built a temporary table (here, for a GROUP BY) instead of aggregating the rows as they stream in.
- **est. cost** is the optimizer's own estimate, in its internal units, read from the highest step of the EXPLAIN plan that carries one (a final LIMIT or aggregate often carries none). Lower means it expects less work. Compare it between designs of one experiment, not across experiments.
- **rows fetched** is how many rows the table and index access steps handed to the rest of the plan (EXPLAIN ANALYZE actual rows x loops). With a LIMIT, an index scan can stop after 20.
- **first ms** is the first run after each design is built; **median ms** and the **middle half** (25th to 75th percentile) come from the other runs. Two designs whose middle halves overlap are a tie.

### 3.1 order_vs_filter: Filter versus ordering, isolated on the fact table

Query Q7CORE ('all',). Q7 filters on side and orders by rating with a LIMIT. The filter and the sort want different indexes. Which does MySQL serve, and does composite column order change the answer?

**Plan**

| # | design | index used | main access path | sort? | temp table? | est. cost | rows fetched |
| ---: | --- | --- | --- | --- | --- | ---: | ---: |
| 1 | no index | (none) | Table scan on pgs | YES | no | 5868 | 58,120 |
| 2 | INDEX(rating) | ix_pgs_rating | Index range scan on pgs (reverse) | no | no | 5868 | 20 |
| 3 | INDEX(side, rating) | ix_pgs_side_rating | Index range scan on pgs (reverse) | no | no | 5868 | 20 |
| 4 | INDEX(rating, side) | ix_pgs_rating_side | Index range scan on pgs (reverse) | no | no | 5868 | 20 |

**Time** (ms; median and middle half of 30 runs)

| # | design | first ms | median ms | middle half | vs #1 |
| ---: | --- | ---: | ---: | ---: | ---: |
| 1 | no index | 8.52 | 8.57 | 8.47-8.76 | baseline |
| 2 | INDEX(rating) | 3.05 | 2.97 | 2.83-3.04 | -65% |
| 3 | INDEX(side, rating) | 2.05 | 1.98 | 1.96-2.03 | -77% |
| 4 | INDEX(rating, side) | 3.01 | 2.88 | 2.86-2.90 | -66% |

- Fastest: #3 INDEX(side, rating), median 1.98 ms.
- No other design overlaps it, so the gap is real, not noise.
- #2 vs #1: 65% faster (8.57 -> 2.97 ms).
- #3 vs #1: 77% faster (8.57 -> 1.98 ms).
- #4 vs #1: 66% faster (8.57 -> 2.88 ms).
- The optimizer gives every design the same cost (5868), so its estimate cannot separate them. Only the clock does.
- Cost estimates were identical in all 3 rounds.

Full plans: `results/order_vs_filter.txt`

### 3.2 covering: Covering index versus lookup

Query Q2 (8480,). Q2 is a point lookup on one player. Does eliminating the table access with a covering index actually show up in the timing?

**Plan**

| # | design | index used | main access path | sort? | temp table? | est. cost | rows fetched |
| ---: | --- | --- | --- | --- | --- | ---: | ---: |
| 1 | FK index only (constraint-supplied) | fk_pgs_player, PRIMARY | Index lookup on pgs | YES | no | 518 | 1,272 |
| 2 | INDEX(player_id, side, acs, rating) | ix_pgs_cover, PRIMARY | Covering index lookup on pgs | YES | YES | 366 | 1,272 |

**Time** (ms; median and middle half of 30 runs)

| # | design | first ms | median ms | middle half | vs #1 |
| ---: | --- | ---: | ---: | ---: | ---: |
| 1 | FK index only (constraint-supplied) | 0.78 | 0.71 | 0.63-0.72 | baseline |
| 2 | INDEX(player_id, side, acs, rating) | 0.90 | 0.84 | 0.83-0.85 | +19% |

- Fastest: #1 FK index only (constraint-supplied), median 0.71 ms.
- No other design overlaps it, so the gap is real, not noise.
- #2 vs #1: 19% slower (0.71 -> 0.84 ms).
- #2 builds a temporary table that #1 does not need.
- Joins in #1: 3 nested-loop, no hash join; driven from pgs (index lookup via fk_pgs_player).
- Joins in #2: 3 nested-loop, no hash join; driven from pgs (covering index lookup via ix_pgs_cover).
- Optimizer's cheapest estimate: #2 INDEX(player_id, side, acs, rating) (cost 366). The clock disagrees: it measured 0.84 ms against 0.71 ms.
- Cost estimates were identical in all 3 rounds.

Full plans: `results/covering.txt`

### 3.3 join_shape: Join order and algorithm across a 3-order-of-magnitude size range

Query Q9 ('Viper', 'Viper', 'Breeze'). Q9 joins a ~30-row reference table to the bridge table to game to series. Which table does MySQL drive from, and does it pick a hash join or nested loop with index lookup?

**Plan**

| # | design | index used | main access path | sort? | temp table? | est. cost | rows fetched |
| ---: | --- | --- | --- | --- | --- | ---: | ---: |
| 1 | no extra index | fk_game_map, PRIMARY | Covering index lookup on pga | YES | no | 852 | 3,078 |
| 2 | INDEX(agent_id) on bridge | fk_game_map, PRIMARY | Covering index lookup on pga | YES | no | 852 | 3,078 |
| 3 | INDEX(patch) on series | fk_game_map, PRIMARY | Covering index lookup on pga | YES | no | 779 | 3,078 |

**Time** (ms; median and middle half of 30 runs)

| # | design | first ms | median ms | middle half | vs #1 |
| ---: | --- | ---: | ---: | ---: | ---: |
| 1 | no extra index | 1.43 | 1.39 | 1.37-1.40 | baseline |
| 2 | INDEX(agent_id) on bridge | 1.42 | 1.38 | 1.35-1.41 | -1% |
| 3 | INDEX(patch) on series | 1.48 | 1.48 | 1.45-1.51 | +7% |

- Fastest: #2 INDEX(agent_id) on bridge, median 1.38 ms.
- Within noise of it (middle halves overlap): #1 no extra index.
- #2 vs #1: 1% faster (1.39 -> 1.38 ms).
- #3 vs #1: 7% slower (1.39 -> 1.48 ms).
- Joins, the same in every design: 3 nested-loop, no hash join; driven from g (index lookup via fk_game_map).
- Optimizer's cheapest estimate: #3 INDEX(patch) on series (cost 779). The clock disagrees: it measured 1.48 ms against 1.38 ms.
- Cost estimates were identical in all 3 rounds.

Full plans: `results/join_shape.txt`

### 3.4 join_masking: Do the dimension joins mask the index decision?

Query Q7 ('all',). Q7 is Q7CORE plus six joins that only attach names. Does the index that wins on the isolated query still make a difference once those joins are part of the plan?

**Plan**

| # | design | index used | main access path | sort? | temp table? | est. cost | rows fetched |
| ---: | --- | --- | --- | --- | --- | ---: | ---: |
| 1 | no index | uq_map_name, fk_game_map, PRIMARY | Index lookup on pgs | YES | no | 18136 | 133,436 |
| 2 | INDEX(side, rating) | uq_map_name, fk_game_map, PRIMARY | Index lookup on pgs | YES | no | 20784 | 133,436 |

**Time** (ms; median and middle half of 30 runs)

| # | design | first ms | median ms | middle half | vs #1 |
| ---: | --- | ---: | ---: | ---: | ---: |
| 1 | no index | 42.53 | 41.38 | 41.29-41.93 | baseline |
| 2 | INDEX(side, rating) | 42.19 | 42.10 | 41.63-42.36 | +2% |

- Fastest: #1 no index, median 41.38 ms.
- Within noise of it (middle halves overlap): #2 INDEX(side, rating).
- #2 vs #1: 2% slower (41.38 -> 42.10 ms).
- Joins, the same in every design: 5 nested-loop, 1 hash.
- Optimizer's cheapest estimate: #1 no index (cost 18136). It agrees with the clock.
- Cost estimates were identical in all 3 rounds.

Full plans: `results/join_masking.txt`

### 3.5 low_selectivity: A low-selectivity index: does the optimizer refuse it?

Query Q7CORE ('all',). side has three values, so an index on side alone matches a third of the table. Does MySQL use it or scan instead, and is its choice the faster one?

**Plan**

| # | design | index used | main access path | sort? | temp table? | est. cost | rows fetched |
| ---: | --- | --- | --- | --- | --- | ---: | ---: |
| 1 | no index | (none) | Table scan on pgs | YES | no | 5868 | 58,120 |
| 2 | INDEX(side) | ix_pgs_side | Index lookup on pgs | YES | no | 2784 | 19,660 |

**Time** (ms; median and middle half of 30 runs)

| # | design | first ms | median ms | middle half | vs #1 |
| ---: | --- | ---: | ---: | ---: | ---: |
| 1 | no index | 8.61 | 8.69 | 8.60-8.90 | baseline |
| 2 | INDEX(side) | 11.29 | 11.25 | 11.20-11.29 | +30% |

- Fastest: #1 no index, median 8.69 ms.
- No other design overlaps it, so the gap is real, not noise.
- #2 vs #1: 30% slower (8.69 -> 11.25 ms).
- Optimizer's cheapest estimate: #2 INDEX(side) (cost 2784). The clock disagrees: it measured 11.25 ms against 8.69 ms.
- Cost estimates were identical in all 3 rounds.

Full plans: `results/low_selectivity.txt`
