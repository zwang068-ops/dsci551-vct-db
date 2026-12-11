"""
The nine-question workload from section E of the proposal.

Each entry carries the real-world question first, then the SQL, then the
database operations it exercises, so the demo and the report can both be
driven straight off this file.
"""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass
class Query:
    key: str
    question: str          # the application question, in English
    sql: str
    params: tuple = ()
    operations: str = ""
    notes: str = ""
    param_help: list[str] = field(default_factory=list)


Q1 = Query(
    key="Q1",
    question="Which five-agent compositions win most often on a given map, "
             "over at least N maps?",
    operations="4-table join, GROUP_CONCAT aggregation, GROUP BY, HAVING, ORDER BY",
    param_help=["map name", "minimum maps played"],
    params=("Ascent", 3),
    sql="""
WITH comp AS (
    SELECT  pga.game_id,
            pgs.team_id,
            GROUP_CONCAT(DISTINCT a.name ORDER BY a.name SEPARATOR ' / ') AS composition
    FROM        player_game_agent pga
    JOIN        player_game_stat  pgs ON pgs.game_id = pga.game_id
                                     AND pgs.player_id = pga.player_id
                                     AND pgs.side = 'all'
    JOIN        agent a ON a.agent_id = pga.agent_id
    JOIN        game  g ON g.game_id  = pga.game_id
    JOIN        map   m ON m.map_id   = g.map_id
    WHERE       m.name = %s
    GROUP BY    pga.game_id, pgs.team_id
)
SELECT      c.composition,
            COUNT(*)                                        AS maps_played,
            SUM(g.winner_team_id = c.team_id)               AS maps_won,
            ROUND(100 * SUM(g.winner_team_id = c.team_id) / COUNT(*), 1) AS win_pct
FROM        comp c
JOIN        game g ON g.game_id = c.game_id
GROUP BY    c.composition
HAVING      maps_played >= %s
ORDER BY    win_pct DESC, maps_played DESC
LIMIT 25
""",
)

Q2 = Query(
    key="Q2",
    question="For one player, how does attack-side ACS compare with defense-side "
             "ACS across their most recent maps?",
    operations="point filter on player_id, ORDER BY date DESC with LIMIT, "
               "conditional aggregation across the three side rows",
    param_help=["player_id"],
    params=(8480,),
    sql="""
SELECT      s.played_at,
            m.name                                                  AS map,
            MAX(CASE WHEN pgs.side = 'all'     THEN pgs.acs END)    AS map_acs,
            MAX(CASE WHEN pgs.side = 'attack'  THEN pgs.acs END)    AS attack_acs,
            MAX(CASE WHEN pgs.side = 'defense' THEN pgs.acs END)    AS defense_acs,
            MAX(CASE WHEN pgs.side = 'all'     THEN pgs.rating END) AS rating
FROM        player_game_stat pgs
JOIN        game   g ON g.game_id   = pgs.game_id
JOIN        series s ON s.series_id = g.series_id
JOIN        map    m ON m.map_id    = g.map_id
WHERE       pgs.player_id = %s
GROUP BY    pgs.game_id, s.played_at, m.name
ORDER BY    s.played_at DESC
LIMIT 20
""",
)

Q3 = Query(
    key="Q3",
    question="Do teams actually perform better on maps they picked themselves "
             "than on maps their opponent picked?",
    operations="non-equi join (team to either side of the fixture), "
               "conditional aggregation, GROUP BY, HAVING",
    param_help=["minimum self-picked maps"],
    params=(2,),
    sql="""
SELECT      t.name                                                   AS team,
            SUM(g.picked_by_team_id = t.team_id)                     AS own_pick_maps,
            ROUND(100 * SUM(g.picked_by_team_id = t.team_id
                            AND g.winner_team_id = t.team_id)
                  / NULLIF(SUM(g.picked_by_team_id = t.team_id), 0), 1)
                                                                     AS own_pick_win_pct,
            SUM(g.picked_by_team_id IS NOT NULL
                AND g.picked_by_team_id <> t.team_id)                AS opp_pick_maps,
            ROUND(100 * SUM(g.picked_by_team_id IS NOT NULL
                            AND g.picked_by_team_id <> t.team_id
                            AND g.winner_team_id = t.team_id)
                  / NULLIF(SUM(g.picked_by_team_id IS NOT NULL
                               AND g.picked_by_team_id <> t.team_id), 0), 1)
                                                                     AS opp_pick_win_pct
FROM        game   g
JOIN        series s ON s.series_id = g.series_id
JOIN        team   t ON t.team_id IN (s.team_a_id, s.team_b_id)
GROUP BY    t.team_id, t.name
HAVING      own_pick_maps >= %s
ORDER BY    own_pick_win_pct DESC
""",
)

Q4 = Query(
    key="Q4",
    question="Does winning the opening round of a half predict winning that half?",
    operations="full scan of the round table, join to half scores on a "
               "three-column key, GROUP BY",
    param_help=[],
    params=(),
    sql="""
WITH opener AS (
    SELECT  game_id,
            CASE WHEN round_no = 1 THEN 'first half' ELSE 'second half' END AS half_label,
            winner_team_id,
            winner_side
    FROM    `round`
    WHERE   round_no IN (1, 13)
)
SELECT      o.half_label,
            COUNT(*)                                            AS halves,
            SUM(gh.rounds_won >= 7)                             AS opener_also_won_half,
            ROUND(100 * SUM(gh.rounds_won >= 7) / COUNT(*), 1)  AS pct
FROM        opener o
JOIN        game_half gh ON gh.game_id = o.game_id
                        AND gh.team_id = o.winner_team_id
                        AND gh.side    = o.winner_side
GROUP BY    o.half_label
ORDER BY    o.half_label
""",
)

Q5 = Query(
    key="Q5",
    question="Which players have the best first-kill to first-death ratio on "
             "duelist agents, over at least N maps?",
    operations="join to the agent reference by role, GROUP BY player, HAVING, ORDER BY",
    param_help=["minimum maps"],
    params=(1,),
    sql="""
SELECT      p.handle,
            COUNT(DISTINCT pgs.game_id)                     AS maps,
            SUM(pgs.first_kills)                            AS first_kills,
            SUM(pgs.first_deaths)                           AS first_deaths,
            ROUND(SUM(pgs.first_kills)
                  / NULLIF(SUM(pgs.first_deaths), 0), 2)    AS fk_fd_ratio
FROM        player_game_stat  pgs
JOIN        player_game_agent pga ON pga.game_id   = pgs.game_id
                                 AND pga.player_id = pgs.player_id
JOIN        agent  a ON a.agent_id  = pga.agent_id
JOIN        player p ON p.player_id = pgs.player_id
WHERE       pgs.side = 'all'
  AND       a.role   = 'Duelist'
GROUP BY    p.player_id, p.handle
HAVING      maps >= %s
ORDER BY    fk_fd_ratio DESC, maps DESC
LIMIT 25
""",
)

Q6 = Query(
    key="Q6",
    question="What is a given team's first-ban profile, and has it shifted "
             "between events?",
    operations="correlated subquery on draft position, highly selective filter, GROUP BY",
    param_help=["team_id"],
    params=(2359,),
    sql="""
SELECT      e.name          AS event,
            m.name          AS banned_map,
            COUNT(*)        AS first_bans
FROM        veto_action v
JOIN        series s ON s.series_id = v.series_id
JOIN        event  e ON e.event_id  = s.event_id
JOIN        map    m ON m.map_id    = v.map_id
WHERE       v.team_id = %s
  AND       v.action  = 'ban'
  AND       v.action_order = (
                SELECT MIN(v2.action_order)
                FROM   veto_action v2
                WHERE  v2.series_id = v.series_id
                  AND  v2.team_id   = v.team_id
                  AND  v2.action    = 'ban')
GROUP BY    e.event_id, e.name, m.map_id, m.name
ORDER BY    e.name, first_bans DESC
""",
)

Q7 = Query(
    key="Q7",
    question="What are the best individual map performances by rating?",
    operations="selective filter on side, ORDER BY rating DESC with LIMIT; "
               "the filter and the sort want different indexes, which is what "
               "makes this the main physical-design experiment",
    param_help=["side ('all' | 'attack' | 'defense')"],
    params=("all",),
    notes="The join_masking experiment runs this query under two index designs. "
          "order_vs_filter runs Q7CORE, the same query without the joins.",
    sql="""
SELECT      p.handle,
            t.name          AS team,
            m.name          AS map,
            e.name          AS event,
            pgs.rating,
            pgs.acs,
            pgs.kills,
            pgs.deaths
FROM        player_game_stat pgs
JOIN        player p ON p.player_id = pgs.player_id
JOIN        team   t ON t.team_id   = pgs.team_id
JOIN        game   g ON g.game_id   = pgs.game_id
JOIN        map    m ON m.map_id    = g.map_id
JOIN        series s ON s.series_id = g.series_id
JOIN        event  e ON e.event_id  = s.event_id
WHERE       pgs.side = %s
  AND       pgs.rating IS NOT NULL
ORDER BY    pgs.rating DESC
LIMIT 20
""",
)

Q8 = Query(
    key="Q8",
    question="Every series between two named teams, with per-map scores and "
             "who picked each map.",
    operations="very selective two-sided predicate, join down to map level, "
               "LEFT JOIN for the decider map that nobody picked",
    param_help=["team_id A", "team_id B"],
    params=(11058, 2359),
    sql="""
SELECT      s.played_at,
            e.name              AS event,
            ta.name             AS team_a,
            tb.name             AS team_b,
            s.score_a,
            s.score_b,
            g.map_order,
            m.name              AS map,
            g.score_a           AS map_score_a,
            g.score_b           AS map_score_b,
            tp.name             AS picked_by
FROM        series s
JOIN        team  ta ON ta.team_id = s.team_a_id
JOIN        team  tb ON tb.team_id = s.team_b_id
JOIN        event e  ON e.event_id = s.event_id
JOIN        game  g  ON g.series_id = s.series_id
JOIN        map   m  ON m.map_id    = g.map_id
LEFT JOIN   team  tp ON tp.team_id  = g.picked_by_team_id
WHERE       (s.team_a_id = %s AND s.team_b_id = %s)
   OR       (s.team_a_id = %s AND s.team_b_id = %s)
ORDER BY    s.played_at DESC, g.map_order
""",
)
Q8.params = (11058, 2359, 2359, 11058)

Q9 = Query(
    key="Q9",
    question="How has one agent's presence on one map moved across patches?",
    operations="4-table join, GROUP BY patch, ORDER BY patch",
    param_help=["agent name", "map name"],
    params=("Viper", "Breeze"),
    sql="""
SELECT      s.patch,
            COUNT(DISTINCT g.game_id)                                   AS maps,
            SUM(a.name = %s)                                            AS picks,
            ROUND(SUM(a.name = %s) / COUNT(DISTINCT g.game_id), 2)      AS picks_per_map
FROM        game g
JOIN        series s ON s.series_id = g.series_id
JOIN        map    m ON m.map_id    = g.map_id
JOIN        player_game_agent pga ON pga.game_id = g.game_id
JOIN        agent  a ON a.agent_id = pga.agent_id
WHERE       m.name = %s
  AND       s.patch IS NOT NULL
GROUP BY    s.patch
ORDER BY    s.patch
""",
)
Q9.params = ("Viper", "Viper", "Breeze")

Q7CORE = Query(
    key="Q7CORE",
    question="Same question as Q7, with the six dimension joins stripped off.",
    operations="filter on side, ORDER BY rating DESC, LIMIT, against the fact "
               "table alone",
    param_help=["side ('all' | 'attack' | 'defense')"],
    params=("all",),
    notes="Q7 joins player, team, game, map, series and event purely to put "
          "names on the output. Those joins cost more than the scan they sit "
          "on, so they mask whichever index serves the filter and the sort. "
          "This variant isolates the one decision the experiment is about. "
          "The full Q7 is still run alongside it, to show the masking.",
    sql="""
SELECT      pgs.player_id,
            pgs.team_id,
            pgs.game_id,
            pgs.rating,
            pgs.acs
FROM        player_game_stat pgs
WHERE       pgs.side = %s
  AND       pgs.rating IS NOT NULL
ORDER BY    pgs.rating DESC
LIMIT 20
""",
)

WORKLOAD: dict[str, Query] = {
    q.key: q for q in (Q1, Q2, Q3, Q4, Q5, Q6, Q7, Q7CORE, Q8, Q9)
}


def get(key: str) -> Query:
    return WORKLOAD[key.upper()]
