"""
Stage 1: fetch vlr.gg pages into a local cache.

Throttled, resumable, and it never refetches a page already on disk, so the
parser can be rewritten and replayed as many times as needed without touching
the network again. That is the mitigation named in the proposal for vlr.gg
having no API contract.

    python -m src.vlr_fetch --event 2004
    python -m src.vlr_fetch --event 2004 --limit 40
    python -m src.vlr_fetch --match 314642
"""

from __future__ import annotations

import argparse
import re
import sys
import time
from pathlib import Path

import requests
from bs4 import BeautifulSoup

BASE = "https://www.vlr.gg"
CACHE = Path(__file__).resolve().parent.parent / "cache"
DELAY_SEC = 2.0  # one request per two seconds, matching the proposal

HEADERS = {
    # Say what is asking and how often, the same courtesy Liquipedia
    # requires and vlr.gg deserves.
    "User-Agent": (
        "DSCI551-CourseProject/1.0 (USC graduate coursework; non-commercial; "
        "one request every 2 seconds) python-requests"
    )
}

_MATCH_HREF = re.compile(r"^/(\d+)/[a-z0-9\-]+")


class Fetcher:
    def __init__(self, delay: float = DELAY_SEC, cache: Path = CACHE):
        self.delay = delay
        self.cache = cache
        self.cache.mkdir(parents=True, exist_ok=True)
        self.session = requests.Session()
        self.session.headers.update(HEADERS)
        self._last = 0.0
        self.fetched = 0
        self.skipped = 0

    def _throttle(self) -> None:
        wait = self.delay - (time.monotonic() - self._last)
        if wait > 0:
            time.sleep(wait)
        self._last = time.monotonic()

    def get(self, path: str, cache_name: str) -> str:
        """Return page text, from cache when present."""
        dest = self.cache / cache_name
        if dest.exists() and dest.stat().st_size > 0:
            self.skipped += 1
            return dest.read_text(encoding="utf-8")

        self._throttle()
        url = path if path.startswith("http") else BASE + path
        resp = self.session.get(url, timeout=30)
        resp.raise_for_status()
        dest.write_text(resp.text, encoding="utf-8")
        self.fetched += 1
        return resp.text

    # -- discovery ------------------------------------------------------

    def event_match_ids(self, event_id: int, limit: int | None = None) -> list[int]:
        """Match ids on an event's completed-matches page."""
        ids: list[int] = []
        page = 1
        while True:
            html = self.get(
                f"/event/matches/{event_id}/?series_id=all&page={page}",
                f"event_{event_id}_p{page}.html",
            )
            soup = BeautifulSoup(html, "html.parser")
            found = 0
            for a in soup.select("a.wf-module-item[href]"):
                m = _MATCH_HREF.match(a["href"])
                if not m:
                    continue
                mid = int(m.group(1))
                if mid not in ids:
                    ids.append(mid)
                    found += 1
                if limit and len(ids) >= limit:
                    return ids
            if found == 0:
                break
            page += 1
            if page > 25:
                break
        return ids

    def match(self, match_id: int) -> str:
        return self.get(
            f"/{match_id}/?game=all&tab=overview", f"match_{match_id}.html"
        )


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Fetch vlr.gg pages into ./cache")
    ap.add_argument("--event", type=int, action="append", default=[],
                    help="event id; repeatable")
    ap.add_argument("--match", type=int, action="append", default=[],
                    help="match id; repeatable")
    ap.add_argument("--limit", type=int, default=None,
                    help="cap matches taken per event")
    ap.add_argument("--delay", type=float, default=DELAY_SEC)
    args = ap.parse_args(argv)

    if not args.event and not args.match:
        ap.error("give at least one --event or --match")

    f = Fetcher(delay=args.delay)
    targets: list[int] = list(args.match)

    for ev in args.event:
        print(f"[event {ev}] listing matches...", flush=True)
        ids = f.event_match_ids(ev, limit=args.limit)
        print(f"[event {ev}] {len(ids)} matches", flush=True)
        targets.extend(i for i in ids if i not in targets)

    total = len(targets)
    print(f"fetching {total} match pages at {args.delay}s apart "
          f"(~{total * args.delay / 60:.1f} min if none are cached)", flush=True)

    for n, mid in enumerate(targets, 1):
        try:
            f.match(mid)
        except Exception as exc:  # keep going; a resume will retry
            print(f"  !! match {mid}: {exc}", file=sys.stderr, flush=True)
            continue
        if n % 10 == 0 or n == total:
            print(f"  {n}/{total}  (fetched {f.fetched}, cached {f.skipped})", flush=True)

    print(f"done. {f.fetched} fetched, {f.skipped} served from cache -> {CACHE}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
