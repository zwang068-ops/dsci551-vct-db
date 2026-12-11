-- Ad-hoc queries for the demo: questions outside the nine-query workload.
-- Run them all at once, formatted:
--     mysql -u root vct -t < demo_extra.sql
-- Or paste one at a time into:  mysql -u root vct

-- 1. Which maps get played most, and how long do they take?
--    join + aggregation + GROUP BY + ORDER BY
SELECT m.name                               AS map,
       COUNT(*)                             AS times_played,
       ROUND(AVG(g.duration_sec) / 60, 1)   AS avg_minutes
FROM   game g
JOIN   map  m ON m.map_id = g.map_id
GROUP BY m.map_id, m.name
ORDER BY times_played DESC;

-- 2. Which agents are picked most, grouped by role?
--    join to a reference table + two-level GROUP BY
SELECT a.role,
       a.name     AS agent,
       COUNT(*)   AS picks
FROM   player_game_agent pga
JOIN   agent a ON a.agent_id = pga.agent_id
GROUP BY a.role, a.agent_id, a.name
ORDER BY a.role, picks DESC;

-- 3. How do rounds actually end?
--    aggregation over the largest table, with a window function for the share
SELECT win_condition,
       COUNT(*)                                            AS rounds,
       ROUND(100 * COUNT(*) / SUM(COUNT(*)) OVER (), 1)    AS pct
FROM   `round`
GROUP BY win_condition
ORDER BY rounds DESC;

-- 4. Across every map played, is attack or defense the stronger side?
--    the question the fact table's side dimension exists to answer
SELECT side,
       SUM(rounds_won)                                     AS rounds_won,
       ROUND(100 * SUM(rounds_won) / SUM(SUM(rounds_won)) OVER (), 1) AS pct
FROM   game_half
GROUP BY side;

-- 5. Does winning the first map win the series?
--    join + conditional aggregation
SELECT COUNT(*)                                                          AS series,
       SUM(g.winner_team_id = s.winner_team_id)                          AS map1_winner_won_series,
       ROUND(100 * SUM(g.winner_team_id = s.winner_team_id) / COUNT(*), 1) AS pct
FROM   game   g
JOIN   series s ON s.series_id = g.series_id
WHERE  g.map_order = 1
  AND  s.winner_team_id IS NOT NULL;

-- 6. Which maps does each team ban most?
--    3-table join + GROUP BY + HAVING
SELECT t.name     AS team,
       m.name     AS map,
       COUNT(*)   AS bans
FROM   veto_action v
JOIN   team t ON t.team_id = v.team_id
JOIN   map  m ON m.map_id  = v.map_id
WHERE  v.action = 'ban'
GROUP BY t.team_id, t.name, m.map_id, m.name
HAVING bans >= 5
ORDER BY bans DESC
LIMIT 15;

-- 7. Who rates above the tournament average?
--    aggregation + HAVING against a scalar subquery
SELECT p.handle,
       COUNT(*)                 AS maps,
       ROUND(AVG(s.rating), 2)  AS avg_rating
FROM   player_game_stat s
JOIN   player p ON p.player_id = s.player_id
WHERE  s.side = 'all'
GROUP BY p.player_id, p.handle
HAVING maps >= 30
   AND avg_rating > (SELECT AVG(rating) FROM player_game_stat WHERE side = 'all')
ORDER BY avg_rating DESC
LIMIT 15;

-- 8. Which players swing hardest between attack and defense?
--    self-join on the fact table across two values of the side key
SELECT p.handle,
       COUNT(*)                                        AS maps,
       ROUND(AVG(atk.acs), 0)                          AS attack_acs,
       ROUND(AVG(def.acs), 0)                          AS defense_acs,
       ROUND(AVG(atk.acs) - AVG(def.acs), 0)           AS swing
FROM   player_game_stat atk
JOIN   player_game_stat def ON def.game_id   = atk.game_id
                           AND def.player_id = atk.player_id
                           AND def.side      = 'defense'
JOIN   player p ON p.player_id = atk.player_id
WHERE  atk.side = 'attack'
GROUP BY p.player_id, p.handle
HAVING maps >= 30
ORDER BY ABS(AVG(atk.acs) - AVG(def.acs)) DESC
LIMIT 15;
