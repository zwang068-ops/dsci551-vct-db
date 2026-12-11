"""
Stage 2: turn the cached HTML into one CSV per table.

Reads ./cache/match_*.html, writes ./data/*.csv. Touches the network never,
so it is cheap to rerun after a parser or schema change.

    python -m src.build_csv
"""

from __future__ import annotations

import argparse
import csv
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from reference import AGENT_ROLES, DEFAULT_ROLE, LATER_AGENTS, MAPS, normalise_agent  # noqa: E402

ROLES = {**AGENT_ROLES, **LATER_AGENTS}
from vlr_parse import ParseError, parse_match  # noqa: E402

CACHE = ROOT / "cache"
DATA = ROOT / "data"

COLUMNS: dict[str, list[str]] = {
    "map": ["map_id", "name"],
    "agent": ["agent_id", "name", "role"],
    "team": ["team_id", "name", "tag", "region"],
    "player": ["player_id", "handle", "country", "current_team_id"],
    "event": ["event_id", "name", "region", "tier", "start_date", "end_date"],
    "series": ["series_id", "event_id", "stage", "played_at", "patch", "best_of",
               "team_a_id", "team_b_id", "score_a", "score_b", "winner_team_id"],
    "veto_action": ["series_id", "action_order", "team_id", "action", "map_id"],
    "game": ["game_id", "series_id", "map_order", "map_id", "picked_by_team_id",
             "duration_sec", "score_a", "score_b", "winner_team_id"],
    "game_half": ["game_id", "team_id", "side", "rounds_won"],
    "round": ["game_id", "round_no", "winner_team_id", "winner_side", "win_condition"],
    "player_game_agent": ["game_id", "player_id", "agent_id"],
    "player_game_stat": ["game_id", "player_id", "side", "team_id", "rating", "acs",
                         "kills", "deaths", "assists", "kast_pct", "adr", "hs_pct",
                         "first_kills", "first_deaths"],
}


# Column bounds, mirroring the MySQL types in schema.sql. A value outside
# these is not something to coerce into range: it is a scraped value we have
# no reason to trust, so it becomes NULL and gets counted in the cleaning
# report. vlr.gg has at least one row with a negative first_deaths, which is
# impossible, and one bad cell should not cost a 58,000-row load.
BOUNDS: dict[str, dict[str, tuple]] = {
    "player_game_stat": {
        "rating": (0, 99.99), "acs": (0, 65535),
        "kills": (0, 255), "deaths": (0, 255), "assists": (0, 255),
        "kast_pct": (0, 255), "adr": (0, 65535), "hs_pct": (0, 255),
        "first_kills": (0, 255), "first_deaths": (0, 255),
    },
    "game": {"map_order": (0, 255), "duration_sec": (0, 65535),
             "score_a": (0, 255), "score_b": (0, 255)},
    "game_half": {"rounds_won": (0, 255)},
    "round": {"round_no": (0, 255)},
    "series": {"score_a": (0, 255), "score_b": (0, 255), "best_of": (0, 255)},
    "veto_action": {"action_order": (0, 255)},
}


def clean_rows(table: str, rows: list[dict]) -> tuple[list[dict], dict[str, int], int]:
    """Null out values the schema cannot hold; report what was dropped and checked."""
    bounds = BOUNDS.get(table)
    if not bounds:
        return rows, {}, 0
    dropped: dict[str, int] = {}
    checked = 0
    for r in rows:
        for col, (lo, hi) in bounds.items():
            v = r.get(col)
            if v is None or v == "":
                continue
            checked += 1
            try:
                n = float(v)
            except (TypeError, ValueError):
                r[col] = None
                dropped[col] = dropped.get(col, 0) + 1
                continue
            if n < lo or n > hi:
                r[col] = None
                dropped[col] = dropped.get(col, 0) + 1
    return rows, dropped, checked


class Registry:
    """Assigns surrogate ids to the reference tables and dedupes everything."""

    def __init__(self) -> None:
        self.maps: dict[str, int] = {m: i + 1 for i, m in enumerate(MAPS)}
        seeded = sorted(set(normalise_agent(n) for n in AGENT_ROLES))
        seeded += [a for a in LATER_AGENTS if a not in seeded]
        self.agents: dict[str, int] = {a: i + 1 for i, a in enumerate(seeded)}
        self.new_maps: set[str] = set()
        self.new_agents: set[str] = set()

    def map_id(self, name: str | None) -> int | None:
        if not name:
            return None
        key = name.strip()
        if key not in self.maps:
            self.maps[key] = max(self.maps.values(), default=0) + 1
            self.new_maps.add(key)
        return self.maps[key]

    def agent_id(self, name: str | None) -> int | None:
        if not name:
            return None
        key = normalise_agent(name)
        if key not in self.agents:
            self.agents[key] = max(self.agents.values(), default=0) + 1
            self.new_agents.add(key)
        return self.agents[key]


def build(cache_dir: Path = CACHE, out_dir: Path = DATA) -> dict[str, int]:
    out_dir.mkdir(parents=True, exist_ok=True)
    reg = Registry()

    rows: dict[str, list[dict]] = {k: [] for k in COLUMNS}
    seen_team: dict[int, dict] = {}
    seen_player: dict[int, dict] = {}
    seen_event: dict[int, dict] = {}
    seen_veto_key: set[tuple] = set()
    ok = failed = 0

    files = sorted(cache_dir.glob("match_*.html"))
    if not files:
        raise SystemExit(f"no cached match pages in {cache_dir}; run src.vlr_fetch first")

    for path in files:
        m = re.search(r"match_(\d+)\.html$", path.name)
        if not m:
            continue
        sid = int(m.group(1))
        try:
            pm = parse_match(path.read_text(encoding="utf-8"), sid)
        except (ParseError, Exception) as exc:  # noqa: BLE001 - report and continue
            print(f"  !! {path.name}: {exc}", file=sys.stderr)
            failed += 1
            continue
        ok += 1

        ev = getattr(pm, "event", None)
        if ev and ev.get("event_id"):
            seen_event.setdefault(ev["event_id"], {
                "event_id": ev["event_id"], "name": ev.get("name"),
                "region": None, "tier": None, "start_date": None, "end_date": None,
            })

        for t in pm.teams:
            tid = t.get("team_id")
            if not tid:
                continue
            rec = seen_team.setdefault(tid, {
                "team_id": tid, "name": t.get("name"),
                "tag": None, "region": None,
            })
            # vlr.gg's own abbreviation, read off the player rows
            if rec.get("tag") is None and pm.team_tags.get(tid):
                rec["tag"] = pm.team_tags[tid]

        for p in pm.players:
            if p.get("player_id"):
                seen_player[p["player_id"]] = {
                    "player_id": p["player_id"], "handle": p.get("handle"),
                    "country": p.get("country"),
                    "current_team_id": p.get("current_team_id"),
                }

        rows["series"].append(pm.series)

        for v in pm.veto:
            key = (v["series_id"], v["action_order"])
            if key in seen_veto_key:
                continue
            seen_veto_key.add(key)
            mid = reg.map_id(v.pop("map_name", None))
            if mid is None:
                continue
            v["map_id"] = mid
            rows["veto_action"].append(v)

        for g in pm.games:
            g = dict(g)
            g["map_id"] = reg.map_id(g.pop("map_name", None))
            if g["map_id"] is None:
                continue
            rows["game"].append(g)

        rows["game_half"].extend(pm.halves)
        rows["round"].extend(pm.rounds)
        rows["player_game_stat"].extend(pm.stats)

        for pa in pm.player_agents:
            pa = dict(pa)
            pa["agent_id"] = reg.agent_id(pa.pop("agent_name", None))
            if pa["agent_id"] is None:
                continue
            rows["player_game_agent"].append(pa)

    # dedupe the many-to-many bridge (same agent can appear twice in markup)
    rows["player_game_agent"] = list(
        {(r["game_id"], r["player_id"], r["agent_id"]): r
         for r in rows["player_game_agent"]}.values()
    )

    rows["team"] = list(seen_team.values())
    rows["player"] = list(seen_player.values())
    rows["event"] = list(seen_event.values())
    rows["map"] = [{"map_id": i, "name": n} for n, i in sorted(reg.maps.items(), key=lambda kv: kv[1])]
    rows["agent"] = [
        {"agent_id": i, "name": n,
         "role": ROLES.get(n, ROLES.get(n.replace("/", ""), DEFAULT_ROLE))}
        for n, i in sorted(reg.agents.items(), key=lambda kv: kv[1])
    ]

    # a player row must exist before the stat rows that reference it; the
    # current_team_id must be a team we actually saw
    valid_teams = set(seen_team)
    for p in rows["player"]:
        if p["current_team_id"] not in valid_teams:
            p["current_team_id"] = None

    cleaning: dict[str, dict[str, int]] = {}
    checked_total = 0
    for table in rows:
        rows[table], dropped, checked = clean_rows(table, rows[table])
        checked_total += checked
        if dropped:
            cleaning[table] = dropped

    # Saved so the report and the app quote the same count the build printed.
    nulled_total = sum(n for cols in cleaning.values() for n in cols.values())
    (out_dir / "cleaning_report.json").write_text(json.dumps({
        "matches_parsed": ok,
        "matches_failed": failed,
        "values_checked": checked_total,
        "total_nulled": nulled_total,
        "nulled": cleaning,
        "new_agents_role_defaulted": sorted(reg.new_agents),
        "new_maps": sorted(reg.new_maps),
    }, indent=2))

    counts = {}
    for table, cols in COLUMNS.items():
        dest = out_dir / f"{table}.csv"
        with dest.open("w", newline="", encoding="utf-8") as fh:
            w = csv.DictWriter(fh, fieldnames=cols, extrasaction="ignore")
            w.writeheader()
            for r in rows[table]:
                w.writerow({c: r.get(c) for c in cols})
        counts[table] = len(rows[table])

    print(f"parsed {ok} matches ({failed} failed)")
    if reg.new_maps:
        print(f"  new maps seen: {sorted(reg.new_maps)}")
    if reg.new_agents:
        print(f"  new agents seen (role defaulted): {sorted(reg.new_agents)}")
    print(f"  cleaning: {checked_total:,} numeric values checked, {nulled_total} set to NULL")
    if cleaning:
        for t, cols in cleaning.items():
            for c, n in sorted(cols.items()):
                print(f"    {t}.{c}: {n}")
    for t, n in counts.items():
        print(f"  {t:<20} {n:>8,}")
    return counts


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--cache", type=Path, default=CACHE)
    ap.add_argument("--out", type=Path, default=DATA)
    a = ap.parse_args()
    build(a.cache, a.out)
