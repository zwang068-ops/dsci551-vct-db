-- DSCI 551 Course Project: VCT Valorant Match Database
-- Zion Wang
-- Built and measured on MySQL 26.10
--
-- Base schema. The only indexes are the primary keys, three UNIQUE
-- constraints (map name, agent name, one game per map slot in a series) and
-- the indexes MySQL creates for foreign keys. No secondary index is added for
-- performance, so the physical-design experiments start from a clean "before"
-- state. The indexes they test are defined in src/experiments.py, which
-- creates and drops them.
--
-- STATS_SAMPLE_PAGES=1000 on every table: the optimizer's statistics are built
-- from every page (the largest table is ~420 pages) instead of a random 20.
-- With the default sample, two runs on MySQL 26.10 estimated the 58,120-row
-- fact table at 56,750 and 61,471 rows, and plan costs moved with the estimate.

DROP DATABASE IF EXISTS vct;
CREATE DATABASE vct CHARACTER SET utf8mb4 COLLATE utf8mb4_0900_ai_ci;
USE vct;

-- ---------------------------------------------------------------
-- Reference tables (small, fixed, seeded not scraped)
-- ---------------------------------------------------------------

CREATE TABLE map (
    map_id      TINYINT UNSIGNED NOT NULL,
    name        VARCHAR(30)      NOT NULL,
    PRIMARY KEY (map_id),
    UNIQUE KEY uq_map_name (name)
) ENGINE=InnoDB STATS_SAMPLE_PAGES=1000;

CREATE TABLE agent (
    agent_id    TINYINT UNSIGNED NOT NULL,
    name        VARCHAR(30)      NOT NULL,
    role        ENUM('Duelist','Initiator','Controller','Sentinel') NOT NULL,
    PRIMARY KEY (agent_id),
    UNIQUE KEY uq_agent_name (name)
) ENGINE=InnoDB STATS_SAMPLE_PAGES=1000;

-- ---------------------------------------------------------------
-- Competitors
-- ---------------------------------------------------------------

CREATE TABLE team (
    team_id     INT UNSIGNED NOT NULL,          -- vlr.gg team id
    name        VARCHAR(100) NOT NULL,
    tag         VARCHAR(12)  NULL,
    region      VARCHAR(20)  NULL,
    PRIMARY KEY (team_id)
) ENGINE=InnoDB STATS_SAMPLE_PAGES=1000;

CREATE TABLE player (
    player_id        INT UNSIGNED NOT NULL,     -- vlr.gg player id
    handle           VARCHAR(50)  NOT NULL,
    country          VARCHAR(60)  NULL,
    current_team_id  INT UNSIGNED NULL,
    PRIMARY KEY (player_id),
    CONSTRAINT fk_player_team FOREIGN KEY (current_team_id)
        REFERENCES team (team_id) ON DELETE SET NULL
) ENGINE=InnoDB STATS_SAMPLE_PAGES=1000;

-- ---------------------------------------------------------------
-- Competition hierarchy
-- ---------------------------------------------------------------

CREATE TABLE event (
    event_id    INT UNSIGNED NOT NULL,          -- vlr.gg event id
    name        VARCHAR(150) NOT NULL,
    region      VARCHAR(20)  NULL,
    tier        VARCHAR(30)  NULL,
    start_date  DATE         NULL,
    end_date    DATE         NULL,
    PRIMARY KEY (event_id)
) ENGINE=InnoDB STATS_SAMPLE_PAGES=1000;

CREATE TABLE series (
    series_id       INT UNSIGNED NOT NULL,      -- vlr.gg match id
    event_id        INT UNSIGNED NOT NULL,
    stage           VARCHAR(120) NULL,
    played_at       DATETIME     NOT NULL,      -- UTC
    patch           VARCHAR(12)  NULL,
    best_of         TINYINT UNSIGNED NULL,
    team_a_id       INT UNSIGNED NOT NULL,
    team_b_id       INT UNSIGNED NOT NULL,
    score_a         TINYINT UNSIGNED NOT NULL,
    score_b         TINYINT UNSIGNED NOT NULL,
    winner_team_id  INT UNSIGNED NULL,
    PRIMARY KEY (series_id),
    CONSTRAINT fk_series_event  FOREIGN KEY (event_id)       REFERENCES event (event_id),
    CONSTRAINT fk_series_team_a FOREIGN KEY (team_a_id)      REFERENCES team (team_id),
    CONSTRAINT fk_series_team_b FOREIGN KEY (team_b_id)      REFERENCES team (team_id),
    CONSTRAINT fk_series_winner FOREIGN KEY (winner_team_id) REFERENCES team (team_id)
) ENGINE=InnoDB STATS_SAMPLE_PAGES=1000;

CREATE TABLE veto_action (
    series_id     INT UNSIGNED     NOT NULL,
    action_order  TINYINT UNSIGNED NOT NULL,
    team_id       INT UNSIGNED     NULL,        -- NULL for the "remains" map
    action        ENUM('ban','pick','remains') NOT NULL,
    map_id        TINYINT UNSIGNED NOT NULL,
    PRIMARY KEY (series_id, action_order),
    CONSTRAINT fk_veto_series FOREIGN KEY (series_id) REFERENCES series (series_id) ON DELETE CASCADE,
    CONSTRAINT fk_veto_team   FOREIGN KEY (team_id)   REFERENCES team (team_id),
    CONSTRAINT fk_veto_map    FOREIGN KEY (map_id)    REFERENCES map (map_id)
) ENGINE=InnoDB STATS_SAMPLE_PAGES=1000;

CREATE TABLE game (
    game_id            INT UNSIGNED     NOT NULL,   -- vlr.gg game id
    series_id          INT UNSIGNED     NOT NULL,
    map_order          TINYINT UNSIGNED NOT NULL,
    map_id             TINYINT UNSIGNED NOT NULL,
    picked_by_team_id  INT UNSIGNED     NULL,       -- NULL when the map was the decider
    duration_sec       SMALLINT UNSIGNED NULL,
    score_a            TINYINT UNSIGNED NOT NULL,
    score_b            TINYINT UNSIGNED NOT NULL,
    winner_team_id     INT UNSIGNED     NULL,
    PRIMARY KEY (game_id),
    UNIQUE KEY uq_game_series_order (series_id, map_order),
    CONSTRAINT fk_game_series FOREIGN KEY (series_id)         REFERENCES series (series_id) ON DELETE CASCADE,
    CONSTRAINT fk_game_map    FOREIGN KEY (map_id)            REFERENCES map (map_id),
    CONSTRAINT fk_game_picked FOREIGN KEY (picked_by_team_id) REFERENCES team (team_id),
    CONSTRAINT fk_game_winner FOREIGN KEY (winner_team_id)    REFERENCES team (team_id)
) ENGINE=InnoDB STATS_SAMPLE_PAGES=1000;

-- One team's round total on one side of one map.
CREATE TABLE game_half (
    game_id     INT UNSIGNED     NOT NULL,
    team_id     INT UNSIGNED     NOT NULL,
    side        ENUM('attack','defense') NOT NULL,
    rounds_won  TINYINT UNSIGNED NOT NULL,
    PRIMARY KEY (game_id, team_id, side),
    CONSTRAINT fk_half_game FOREIGN KEY (game_id) REFERENCES game (game_id) ON DELETE CASCADE,
    CONSTRAINT fk_half_team FOREIGN KEY (team_id) REFERENCES team (team_id)
) ENGINE=InnoDB STATS_SAMPLE_PAGES=1000;

CREATE TABLE `round` (
    game_id         INT UNSIGNED     NOT NULL,
    round_no        TINYINT UNSIGNED NOT NULL,
    winner_team_id  INT UNSIGNED     NOT NULL,
    winner_side     ENUM('attack','defense') NOT NULL,
    win_condition   ENUM('elimination','detonation','defuse','time') NOT NULL,
    PRIMARY KEY (game_id, round_no),
    CONSTRAINT fk_round_game FOREIGN KEY (game_id)        REFERENCES game (game_id) ON DELETE CASCADE,
    CONSTRAINT fk_round_team FOREIGN KEY (winner_team_id) REFERENCES team (team_id)
) ENGINE=InnoDB STATS_SAMPLE_PAGES=1000;

-- Many-to-many: a player can switch agents inside one map.
CREATE TABLE player_game_agent (
    game_id   INT UNSIGNED     NOT NULL,
    player_id INT UNSIGNED     NOT NULL,
    agent_id  TINYINT UNSIGNED NOT NULL,
    PRIMARY KEY (game_id, player_id, agent_id),
    CONSTRAINT fk_pga_game   FOREIGN KEY (game_id)   REFERENCES game (game_id) ON DELETE CASCADE,
    CONSTRAINT fk_pga_player FOREIGN KEY (player_id) REFERENCES player (player_id),
    CONSTRAINT fk_pga_agent  FOREIGN KEY (agent_id)  REFERENCES agent (agent_id)
) ENGINE=InnoDB STATS_SAMPLE_PAGES=1000;

-- The fact table. One row per player, per map, per scope.
-- 'all' is the whole map; 'attack' and 'defense' are that player's halves.
CREATE TABLE player_game_stat (
    game_id       INT UNSIGNED     NOT NULL,
    player_id     INT UNSIGNED     NOT NULL,
    side          ENUM('all','attack','defense') NOT NULL,
    team_id       INT UNSIGNED     NOT NULL,   -- team at the time of this map
    rating        DECIMAL(4,2)     NULL,
    acs           SMALLINT UNSIGNED NULL,
    kills         TINYINT UNSIGNED NULL,
    deaths        TINYINT UNSIGNED NULL,
    assists       TINYINT UNSIGNED NULL,
    kast_pct      TINYINT UNSIGNED NULL,
    adr           SMALLINT UNSIGNED NULL,
    hs_pct        TINYINT UNSIGNED NULL,
    first_kills   TINYINT UNSIGNED NULL,
    first_deaths  TINYINT UNSIGNED NULL,
    PRIMARY KEY (game_id, player_id, side),
    CONSTRAINT fk_pgs_game   FOREIGN KEY (game_id)   REFERENCES game (game_id) ON DELETE CASCADE,
    CONSTRAINT fk_pgs_player FOREIGN KEY (player_id) REFERENCES player (player_id),
    CONSTRAINT fk_pgs_team   FOREIGN KEY (team_id)   REFERENCES team (team_id)
) ENGINE=InnoDB STATS_SAMPLE_PAGES=1000;
