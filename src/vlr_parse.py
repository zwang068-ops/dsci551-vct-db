"""
Stage 2 of the pipeline: parse cached vlr.gg match HTML into typed Python dicts.

The DOM contract below was read off a live VCT match page, not guessed:

  .match-header-event              -> href /event/{event_id}/...
  .match-header-event-series       -> stage text
  .moment-tz-convert[data-utc-ts]  -> "YYYY-MM-DD HH:MM:SS" in UTC
  .match-header-vs  a[href=/team/{id}/..] , .match-header-vs-score
  .match-header-note               -> veto string
  .vm-stats-game[data-game-id]     -> one per map, plus a synthetic "all" block
    .vm-stats-game-header
      .team / .team.mod-right  ->  .team-name, .score(.mod-win), .mod-t, .mod-ct
      .map .map-name span      ->  first text node is the map name
      .map .map-name .picked.mod-1|.mod-2 -> which side of the header picked it
      .map-duration            ->  "MM:SS"
    .vlr-rounds-row-col        ->  .rnd-num + two .rnd-sq; winner carries
                                   .mod-win plus .mod-t/.mod-ct, and an <img>
                                   whose filename is the win condition
    .ovw-table (two, one per team)
      .ovw-row (non .mod-head)
        .ovw-cell.mod-player  -> i.flag[title], a[href=/player/{id}/..],
                                 .ovw-player-name, .ovw-player-tag
        .ovw-cell.mod-agents  -> img[title] per agent used
        .ovw-cell[data-col]   -> rating2 acs kd-diff kast adr hsp fb fd fk-diff
        .ovw-cell.mod-kda     -> .ovw-kda-stat[data-col=kills|deaths|assists]
        every stat: .side.mod-both / .side.mod-t / .side.mod-ct

In Valorant, T side is attack and CT side is defense, so mod-t -> 'attack'
and mod-ct -> 'defense'.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from bs4 import BeautifulSoup

SIDE_CLASS = {"mod-both": "all", "mod-t": "attack", "mod-ct": "defense"}

WIN_CONDITION = {
    "elim": "elimination",
    "boom": "detonation",
    "defuse": "defuse",
    "time": "time",
}

_ID_RE = re.compile(r"/(?:event|team|player)/(\d+)/")


class ParseError(Exception):
    pass


def _id_from_href(href: str | None) -> int | None:
    if not href:
        return None
    m = _ID_RE.search(href)
    return int(m.group(1)) if m else None


def _txt(node) -> str:
    """Text with all runs of whitespace (vlr.gg markup is full of tabs) collapsed."""
    if node is None:
        return ""
    return re.sub(r"\s+", " ", node.get_text(" ", strip=True)).strip()


def _int(s: str | None) -> int | None:
    if s is None:
        return None
    s = s.strip().replace("%", "").replace("+", "")
    if s in ("", "-", "/"):
        return None
    try:
        return int(s)
    except ValueError:
        return None


def _dec(s: str | None) -> float | None:
    if s is None:
        return None
    s = s.strip()
    if s in ("", "-", "/"):
        return None
    try:
        return float(s)
    except ValueError:
        return None


def _duration_to_sec(s: str | None) -> int | None:
    if not s or ":" not in s:
        return None
    parts = [int(p) for p in s.strip().split(":")]
    if len(parts) == 2:
        return parts[0] * 60 + parts[1]
    if len(parts) == 3:
        return parts[0] * 3600 + parts[1] * 60 + parts[2]
    return None


def _sides(cell) -> dict[str, str]:
    """Pull the mod-both / mod-t / mod-ct triple out of a stat cell."""
    out: dict[str, str] = {}
    for span in cell.select(".side"):
        for c in span.get("class", []):
            if c in SIDE_CLASS:
                out[SIDE_CLASS[c]] = span.get_text(strip=True)
                break
    return out


@dataclass
class ParsedMatch:
    series: dict[str, Any]
    teams: list[dict[str, Any]] = field(default_factory=list)
    players: list[dict[str, Any]] = field(default_factory=list)
    veto: list[dict[str, Any]] = field(default_factory=list)
    games: list[dict[str, Any]] = field(default_factory=list)
    halves: list[dict[str, Any]] = field(default_factory=list)
    rounds: list[dict[str, Any]] = field(default_factory=list)
    player_agents: list[dict[str, Any]] = field(default_factory=list)
    stats: list[dict[str, Any]] = field(default_factory=list)
    # team_id -> vlr.gg's own abbreviation, harvested from the player rows.
    # The veto string writes teams by this tag ("EG ban Lotus"), not by name,
    # so it is the only reliable way to attribute a draft action.
    team_tags: dict[int, str] = field(default_factory=dict)


def parse_match(html: str, series_id: int) -> ParsedMatch:
    soup = BeautifulSoup(html, "html.parser")

    # ---- series header -------------------------------------------------
    ev_a = soup.select_one("a.match-header-event")
    if ev_a is None:
        raise ParseError(f"series {series_id}: no .match-header-event")
    event_id = _id_from_href(ev_a.get("href"))
    # Inside the link: a wrapper <div> whose first child div is the event name
    # and whose .match-header-event-series sibling is the stage.
    stage_div = ev_a.select_one(".match-header-event-series")
    stage = _txt(stage_div) or None
    name_div = None
    if stage_div is not None and stage_div.parent is not None:
        name_div = stage_div.parent.find("div", recursive=False)
    if name_div is None or name_div is stage_div:
        name_div = ev_a.find("div")
    event_name = _txt(name_div)
    if stage and event_name.endswith(stage):
        event_name = event_name[: -len(stage)].strip()

    ts_node = soup.select_one(".moment-tz-convert[data-utc-ts]")
    if ts_node is None:
        raise ParseError(f"series {series_id}: no timestamp")
    played_at = ts_node["data-utc-ts"]

    patch = None
    for div in soup.select(".match-header-date div"):
        t = _txt(div)
        if t.lower().startswith("patch"):
            patch = t.split(None, 1)[1].strip()
            break

    vs = soup.select_one(".match-header-vs")
    team_links = vs.select("a[href^='/team/']") if vs else []
    if len(team_links) < 2:
        team_links = soup.select(".match-header-link[href^='/team/']")
    if len(team_links) < 2:
        raise ParseError(f"series {series_id}: could not find both team links")

    teams = []
    for a in team_links[:2]:
        teams.append(
            {
                "team_id": _id_from_href(a.get("href")),
                "name": _txt(a.select_one(".wf-title-med") or a).split("\n")[0].strip(),
            }
        )
    team_a_id, team_b_id = teams[0]["team_id"], teams[1]["team_id"]

    score_spans = soup.select(".match-header-vs-score span")
    scores = [_int(_txt(s)) for s in score_spans]
    scores = [s for s in scores if s is not None]
    score_a, score_b = (scores + [0, 0])[:2]

    best_of = None
    for node in soup.select(".match-header-vs-note"):
        t = _txt(node).lower()
        if t.startswith("bo"):
            best_of = _int(t[2:])

    winner = None
    if score_a > score_b:
        winner = team_a_id
    elif score_b > score_a:
        winner = team_b_id

    pm = ParsedMatch(
        series={
            "series_id": series_id,
            "event_id": event_id,
            "stage": stage,
            "played_at": played_at,
            "patch": patch,
            "best_of": best_of,
            "team_a_id": team_a_id,
            "team_b_id": team_b_id,
            "score_a": score_a,
            "score_b": score_b,
            "winner_team_id": winner,
        },
        teams=teams,
    )
    pm.event = {"event_id": event_id, "name": event_name}  # type: ignore[attr-defined]

    # ---- games ---------------------------------------------------------
    # Parsed BEFORE the veto, because the player rows are where the team
    # tags live and the veto needs them to attribute each action.
    order_by_gid: dict[str, int] = {}
    for item in soup.select(".vm-stats-gamesnav-item"):
        gid = item.get("data-game-id")
        if gid and gid != "all":
            lead = _txt(item).split()
            order_by_gid[gid] = _int(lead[0]) if lead and lead[0].isdigit() else len(order_by_gid) + 1

    for block in soup.select(".vm-stats-game"):
        gid = block.get("data-game-id")
        if not gid or gid == "all":
            continue
        _parse_game(block, int(gid), order_by_gid.get(gid, 0), pm)

    # ---- veto ----------------------------------------------------------
    note = soup.select_one(".match-header-note")
    if note is not None:
        pm.veto = parse_veto(_txt(note), series_id, teams, pm.team_tags)

    return pm


def parse_veto(
    note: str,
    series_id: int,
    teams: list[dict],
    tags: dict[int, str] | None = None,
) -> list[dict]:
    """'LEV ban Split; G2 ban Sunset; ...; Lotus remains' -> ordered actions.

    The tokens are vlr.gg's team abbreviations, so they are matched against the
    tags harvested from the player rows. Matching them against full team names
    instead fails on every team whose tag is not a prefix of its name
    ('C9' / 'Cloud9', 'EG' / 'Evil Geniuses', '100T' / '100 Thieves'), which
    silently drops the majority of draft actions.
    """
    actions = []
    by_tag: dict[str, int] = {}
    for tid, tag in (tags or {}).items():
        t = (tag or "").strip().upper()
        if t:
            by_tag.setdefault(t, tid)

    by_name = {}
    for t in teams:
        name = (t.get("name") or "").upper()
        if name:
            by_name[name] = t["team_id"]

    def match_team(token: str) -> int | None:
        tok = token.strip().upper()
        if tok in by_tag:
            return by_tag[tok]
        # Fall back to the name heuristic only when no tag was captured,
        # which happens on a page with no player tables (a forfeit).
        for name, tid in by_name.items():
            if name.startswith(tok) or name.replace(" ", "").startswith(tok):
                return tid
        return None

    for i, chunk in enumerate(p.strip() for p in note.split(";") if p.strip()):
        parts = chunk.split()
        if not parts:
            continue
        if parts[-1].lower() == "remains":
            actions.append(
                {
                    "series_id": series_id,
                    "action_order": i + 1,
                    "team_id": None,
                    "action": "remains",
                    "map_name": " ".join(parts[:-1]).strip(),
                }
            )
            continue
        if len(parts) < 3:
            continue
        verb = parts[1].lower()
        if verb not in ("ban", "pick"):
            continue
        actions.append(
            {
                "series_id": series_id,
                "action_order": i + 1,
                "team_id": match_team(parts[0]),
                "action": verb,
                "map_name": " ".join(parts[2:]).strip(),
            }
        )
    return actions


def _parse_game(block, game_id: int, map_order: int, pm: ParsedMatch) -> None:
    header = block.select_one(".vm-stats-game-header")
    if header is None:
        raise ParseError(f"game {game_id}: no header")

    team_blocks = header.select(".team")
    if len(team_blocks) < 2:
        raise ParseError(f"game {game_id}: expected two team blocks")

    # header order is left team, then .team.mod-right
    side_ids = [pm.series["team_a_id"], pm.series["team_b_id"]]

    scores, halves = [], []
    for idx, tb in enumerate(team_blocks[:2]):
        team_id = side_ids[idx]
        scores.append(_int(_txt(tb.select_one(".score"))) or 0)
        # read half scores BY CLASS, never by position: the left team shows
        # attack-then-defense and the right team shows defense-then-attack.
        for span in tb.select(".mod-t, .mod-ct"):
            classes = span.get("class", [])
            if "score" in classes:
                continue
            side = "attack" if "mod-t" in classes else "defense"
            val = _int(_txt(span))
            if val is not None:
                halves.append(
                    {"game_id": game_id, "team_id": team_id, "side": side, "rounds_won": val}
                )

    name_span = header.select_one(".map-name span")
    map_name = None
    if name_span is not None:
        first = next((c for c in name_span.children if isinstance(c, str) and c.strip()), None)
        map_name = first.strip() if first else _txt(name_span).split("\n")[0].strip()

    picked_by = None
    picked = header.select_one(".map-name .picked")
    if picked is not None:
        classes = picked.get("class", [])
        if "mod-1" in classes:
            picked_by = side_ids[0]
        elif "mod-2" in classes:
            picked_by = side_ids[1]

    winner = None
    if scores[0] > scores[1]:
        winner = side_ids[0]
    elif scores[1] > scores[0]:
        winner = side_ids[1]

    pm.games.append(
        {
            "game_id": game_id,
            "series_id": pm.series["series_id"],
            "map_order": map_order,
            "map_name": map_name,
            "picked_by_team_id": picked_by,
            "duration_sec": _duration_to_sec(_txt(header.select_one(".map-duration"))),
            "score_a": scores[0],
            "score_b": scores[1],
            "winner_team_id": winner,
        }
    )
    pm.halves.extend(halves)

    # ---- rounds --------------------------------------------------------
    for col in block.select(".vlr-rounds-row-col"):
        num = _int(_txt(col.select_one(".rnd-num")))
        if num is None:
            continue
        squares = col.select(".rnd-sq")
        for sq_idx, sq in enumerate(squares[:2]):
            classes = sq.get("class", [])
            if "mod-win" not in classes:
                continue
            img = sq.find("img")
            cond = "elimination"
            if img is not None and img.get("src"):
                stem = img["src"].rsplit("/", 1)[-1].split(".")[0]
                cond = WIN_CONDITION.get(stem, "elimination")
            pm.rounds.append(
                {
                    "game_id": game_id,
                    "round_no": num,
                    "winner_team_id": side_ids[sq_idx],
                    "winner_side": "attack" if "mod-t" in classes else "defense",
                    "win_condition": cond,
                }
            )
            break

    # ---- per-player stats ----------------------------------------------
    for tbl_idx, table in enumerate(block.select(".ovw-table")[:2]):
        team_id = side_ids[tbl_idx]
        for row in table.select(".ovw-row"):
            if "mod-head" in row.get("class", []):
                continue
            _parse_player_row(row, game_id, team_id, pm)


def _parse_player_row(row, game_id: int, team_id: int, pm: ParsedMatch) -> None:
    pcell = row.select_one(".ovw-cell.mod-player")
    if pcell is None:
        return
    link = pcell.find("a", href=True)
    player_id = _id_from_href(link["href"]) if link else None
    if player_id is None:
        return

    tag = _txt(pcell.select_one(".ovw-player-tag"))
    if tag:
        pm.team_tags.setdefault(team_id, tag)

    flag = pcell.select_one("i.flag")
    pm.players.append(
        {
            "player_id": player_id,
            "handle": _txt(pcell.select_one(".ovw-player-name")),
            "country": (flag.get("title") if flag else None),
            "current_team_id": team_id,
        }
    )

    for img in row.select(".ovw-cell.mod-agents img"):
        # Only images served from the agent sprite path are agents. Some rows
        # carry other images in this cell (a player avatar, for one), and
        # trusting the title attribute alone let a player handle through as an
        # agent name, which the reference table then silently accepted.
        src = img.get("src") or ""
        if "/agents/" not in src:
            continue
        agent = img.get("title") or img.get("alt")
        if agent:
            pm.player_agents.append(
                {"game_id": game_id, "player_id": player_id, "agent_name": agent.strip()}
            )

    # gather every stat as {scope: {column: value}}
    buckets: dict[str, dict[str, Any]] = {
        s: {"game_id": game_id, "player_id": player_id, "side": s, "team_id": team_id}
        for s in ("all", "attack", "defense")
    }

    col_map = {
        "rating2": ("rating", _dec),
        "acs": ("acs", _int),
        "kast": ("kast_pct", _int),
        "adr": ("adr", _int),
        "hsp": ("hs_pct", _int),
        "fb": ("first_kills", _int),
        "fd": ("first_deaths", _int),
    }

    for cell in row.select(".ovw-cell[data-col]"):
        col = cell.get("data-col")
        if col not in col_map:
            continue  # kd-diff and fk-diff are derivable, so they are not stored
        field_name, caster = col_map[col]
        for scope, raw in _sides(cell).items():
            buckets[scope][field_name] = caster(raw)

    kda_cell = row.select_one(".ovw-cell.mod-kda")
    if kda_cell is not None:
        for stat in kda_cell.select(".ovw-kda-stat[data-col]"):
            col = stat.get("data-col")  # kills | deaths | assists
            if col not in ("kills", "deaths", "assists"):
                continue
            for scope, raw in _sides(stat).items():
                buckets[scope][col] = _int(raw)

    for scope, rec in buckets.items():
        # a map with no attack or defense split still produces an 'all' row
        if scope != "all" and all(
            rec.get(k) is None for k in ("rating", "acs", "kills", "deaths")
        ):
            continue
        pm.stats.append(rec)
