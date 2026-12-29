"""Ingest NBA game lists and play-by-play into DuckDB.

Game lists come from stats.nba.com's LeagueGameFinder (one call per season and
season type); play-by-play comes from PlayByPlayV3 (one call per game). Every raw
response is cached as gzipped JSON under ``data/raw`` so reruns only hit the
network for games not fetched yet, and finished games already in the database
are skipped entirely.

Usage::

    python -m nbawp.ingest                          # last four completed seasons
    python -m nbawp.ingest --seasons 2024-25 --limit 20
    python -m nbawp.ingest --season-types "Regular Season" Playoffs
"""

from __future__ import annotations

import argparse
import gzip
import json
import logging
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

import duckdb
import pandas as pd
from tenacity import (
    before_sleep_log,
    retry,
    stop_after_attempt,
    wait_exponential,
    wait_random,
)
from tqdm import tqdm

log = logging.getLogger("nbawp.ingest")

PROJECT_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_DB = PROJECT_ROOT / "data" / "nba.duckdb"
DEFAULT_RAW = PROJECT_ROOT / "data" / "raw"
DEFAULT_SEASONS = ["2022-23", "2023-24", "2024-25", "2025-26"]
SEASON_TYPES = ("Regular Season", "Playoffs", "PlayIn")
REQUEST_TIMEOUT = 30

SCHEMA = """
CREATE TABLE IF NOT EXISTS games (
    game_id       VARCHAR PRIMARY KEY,
    season        VARCHAR NOT NULL,   -- e.g. '2024-25'
    season_type   VARCHAR NOT NULL,   -- 'Regular Season', 'Playoffs', 'PlayIn'
    game_date     DATE NOT NULL,
    home_team_id  BIGINT NOT NULL,
    home_team     VARCHAR NOT NULL,   -- tricode, e.g. 'BOS'
    away_team_id  BIGINT NOT NULL,
    away_team     VARCHAR NOT NULL,
    home_pts      INTEGER NOT NULL,
    away_pts      INTEGER NOT NULL,
    home_win      BOOLEAN NOT NULL
);

-- One row per play-by-play action, kept close to the raw PlayByPlayV3 feed.
--
-- Order plays by action_id, not action_number. Actions entered late (replay
-- reviews, substitutions) get a high action_number but keep the action_id of
-- when they happened.
--
-- score_home/score_away are filled on scoring plays ('Made Shot', made
-- 'Free Throw') and also on some 'period' and 'Instant Replay' rows, where the
-- feed occasionally carries a stale score. Even on scoring plays they have
-- glitches (out-of-order free throws, brief resets, inflated stretches), so
-- game_states sums each play's points (shot_value, or 1 per made free throw)
-- instead; that sum matches the box score in every game.
CREATE TABLE IF NOT EXISTS pbp (
    game_id        VARCHAR NOT NULL,
    action_number  INTEGER NOT NULL,
    action_id      INTEGER,           -- chronological order within the game
    period         INTEGER NOT NULL,
    clock          VARCHAR,           -- ISO 8601 duration left in the period, e.g. 'PT11M43.00S'
    team_id        BIGINT,
    team_tricode   VARCHAR,
    location       VARCHAR,           -- 'h' home, 'v' visitor, '' neutral
    action_type    VARCHAR,
    sub_type       VARCHAR,
    description    VARCHAR,
    score_home     INTEGER,
    score_away     INTEGER,
    is_field_goal  BOOLEAN,
    shot_result    VARCHAR,
    shot_value     INTEGER,
    person_id      BIGINT,
    player_name    VARCHAR,
    PRIMARY KEY (game_id, action_number)
);

CREATE TABLE IF NOT EXISTS ingest_failures (
    game_id    VARCHAR PRIMARY KEY,
    error      VARCHAR,
    failed_at  TIMESTAMP DEFAULT current_timestamp
);
"""

# The only action types whose score_home/score_away can be trusted.
SCORING_ACTION_TYPES = ("Made Shot", "Free Throw")

PBP_COLUMNS = [
    "game_id", "action_number", "action_id", "period", "clock", "team_id",
    "team_tricode", "location", "action_type", "sub_type", "description",
    "score_home", "score_away", "is_field_goal", "shot_result", "shot_value",
    "person_id", "player_name",
]


# --------------------------------------------------------------------------
# Network fetchers (the only functions that touch stats.nba.com)
# --------------------------------------------------------------------------

_retry = retry(
    stop=stop_after_attempt(5),
    wait=wait_exponential(multiplier=2, max=60) + wait_random(0, 2),
    before_sleep=before_sleep_log(log, logging.WARNING),
    reraise=True,
)


@_retry
def fetch_game_list(season: str, season_type: str) -> dict[str, Any]:
    """Raw LeagueGameFinder response: two rows (one per team) for each game."""
    from nba_api.stats.endpoints import leaguegamefinder

    return leaguegamefinder.LeagueGameFinder(
        season_nullable=season,
        season_type_nullable=season_type,
        league_id_nullable="00",
        timeout=REQUEST_TIMEOUT,
    ).get_dict()


@_retry
def fetch_pbp(game_id: str) -> dict[str, Any]:
    """Raw PlayByPlayV3 response for one game."""
    from nba_api.stats.endpoints import playbyplayv3

    data = playbyplayv3.PlayByPlayV3(game_id=game_id, timeout=REQUEST_TIMEOUT).get_dict()
    if not data.get("game", {}).get("actions"):
        raise ValueError(f"empty play-by-play for {game_id}")
    return data


# --------------------------------------------------------------------------
# Disk cache
# --------------------------------------------------------------------------

@dataclass
class Cache:
    root: Path

    def path(self, *parts: str) -> Path:
        return self.root.joinpath(*parts[:-1], f"{parts[-1]}.json.gz")

    def get(self, *parts: str) -> Any | None:
        p = self.path(*parts)
        if not p.exists():
            return None
        with gzip.open(p, "rt", encoding="utf-8") as f:
            return json.load(f)

    def put(self, data: Any, *parts: str) -> None:
        p = self.path(*parts)
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_suffix(".tmp")
        with gzip.open(tmp, "wt", encoding="utf-8") as f:
            json.dump(data, f)
        tmp.replace(p)  # atomic: an interrupted run never leaves half a file


@dataclass
class Throttle:
    """Keep at least ``pause`` seconds between network requests."""

    pause: float
    _last: float = field(default=0.0, repr=False)

    def wait(self) -> None:
        delay = self._last + self.pause - time.monotonic()
        if delay > 0:
            time.sleep(delay)
        self._last = time.monotonic()


# --------------------------------------------------------------------------
# Transforms (pure functions, unit tested)
# --------------------------------------------------------------------------

def _result_set(raw: dict[str, Any], index: int = 0) -> pd.DataFrame:
    rs = raw["resultSets"][index]
    return pd.DataFrame(rs["rowSet"], columns=rs["headers"])


def games_from_game_list(raw: dict[str, Any], season: str, season_type: str) -> pd.DataFrame:
    """Turn LeagueGameFinder's two-rows-per-game output into one row per finished game.

    Normally the home team's MATCHUP reads 'BOS vs. NYK' and the away team's
    'NYK @ BOS'. Neutral-site games (international games, NBA Cup knockouts) give
    both rows as 'NYK @ BOS', so the designated home team is read from the matchup
    text rather than from which row says 'vs.'. Games without a result yet
    (WL empty) are dropped.
    """
    df = _result_set(raw)
    df = df[df["WL"].notna() & (df["WL"] != "")].copy()
    vs = df["MATCHUP"].str.split(" vs. ", n=1, regex=False)
    at = df["MATCHUP"].str.split(" @ ", n=1, regex=False)
    df["home_abbr"] = [v[0] if len(v) == 2 else a[1] if len(a) == 2 else None
                       for v, a in zip(vs, at)]
    df["home_abbr"] = df.groupby("GAME_ID")["home_abbr"].transform("first")
    is_home = df["TEAM_ABBREVIATION"] == df["home_abbr"]
    cols = {"GAME_ID": "game_id", "GAME_DATE": "game_date", "TEAM_ID": "team_id",
            "TEAM_ABBREVIATION": "team", "PTS": "pts"}
    home = df[is_home][list(cols)].rename(columns=cols).drop_duplicates("game_id")
    away = df[~is_home][list(cols)].rename(columns=cols).drop_duplicates("game_id")
    games = home.merge(away[["game_id", "team_id", "team", "pts"]], on="game_id",
                       suffixes=("_home", "_away"), validate="one_to_one")
    out = pd.DataFrame({
        "game_id": games["game_id"],
        "season": season,
        "season_type": season_type,
        "game_date": pd.to_datetime(games["game_date"]).dt.date,
        "home_team_id": games["team_id_home"].astype("int64"),
        "home_team": games["team_home"],
        "away_team_id": games["team_id_away"].astype("int64"),
        "away_team": games["team_away"],
        "home_pts": games["pts_home"].astype(int),
        "away_pts": games["pts_away"].astype(int),
    })
    out["home_win"] = out["home_pts"] > out["away_pts"]
    dropped = df["GAME_ID"].nunique() - len(out)
    if dropped:
        log.warning("%s %s: %d games without a clean home/away pair were skipped",
                    season, season_type, dropped)
    return out.sort_values(["game_date", "game_id"]).reset_index(drop=True)


def _int_or_none(v: Any) -> int | None:
    if v is None or v == "":
        return None
    return int(v)


def pbp_rows(raw: dict[str, Any], game_id: str) -> pd.DataFrame:
    """Flatten a PlayByPlayV3 response into rows matching the ``pbp`` table."""
    rows = [
        {
            "game_id": game_id,
            "action_number": a["actionNumber"],
            "action_id": a.get("actionId"),
            "period": a["period"],
            "clock": a.get("clock"),
            "team_id": a.get("teamId") or None,
            "team_tricode": a.get("teamTricode") or None,
            "location": a.get("location"),
            "action_type": a.get("actionType"),
            "sub_type": a.get("subType"),
            "description": a.get("description"),
            "score_home": _int_or_none(a.get("scoreHome")),
            "score_away": _int_or_none(a.get("scoreAway")),
            "is_field_goal": bool(a.get("isFieldGoal")),
            "shot_result": a.get("shotResult") or None,
            "shot_value": a.get("shotValue"),
            "person_id": a.get("personId") or None,
            "player_name": a.get("playerName") or None,
        }
        for a in raw["game"]["actions"]
    ]
    df = pd.DataFrame(rows, columns=PBP_COLUMNS)
    # Nullable ints, so missing values reach DuckDB as NULL rather than NaN floats.
    int_cols = ["action_number", "action_id", "period", "team_id", "score_home",
                "score_away", "shot_value", "person_id"]
    df[int_cols] = df[int_cols].astype("Int64")
    # The feed occasionally repeats an action number; keep the last version.
    return df.drop_duplicates(["game_id", "action_number"], keep="last")


# --------------------------------------------------------------------------
# Database
# --------------------------------------------------------------------------

def connect(db_path: Path) -> duckdb.DuckDBPyConnection:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    con = duckdb.connect(str(db_path))
    con.execute(SCHEMA)
    return con


def upsert_games(con: duckdb.DuckDBPyConnection, games: pd.DataFrame) -> None:
    con.register("new_games", games)
    con.execute("INSERT OR REPLACE INTO games SELECT * FROM new_games")
    con.unregister("new_games")


def replace_pbp(con: duckdb.DuckDBPyConnection, game_id: str, rows: pd.DataFrame) -> None:
    con.execute("BEGIN")
    try:
        con.execute("DELETE FROM pbp WHERE game_id = ?", [game_id])
        con.register("new_pbp", rows)
        con.execute(f"INSERT INTO pbp SELECT {', '.join(PBP_COLUMNS)} FROM new_pbp")
        con.unregister("new_pbp")
        con.execute("DELETE FROM ingest_failures WHERE game_id = ?", [game_id])
        con.execute("COMMIT")
    except Exception:
        con.execute("ROLLBACK")
        raise


def record_failure(con: duckdb.DuckDBPyConnection, game_id: str, error: str) -> None:
    con.execute(
        "INSERT OR REPLACE INTO ingest_failures (game_id, error) VALUES (?, ?)",
        [game_id, error[:500]],
    )


def games_with_pbp(con: duckdb.DuckDBPyConnection) -> set[str]:
    return {r[0] for r in con.execute("SELECT DISTINCT game_id FROM pbp").fetchall()}


# --------------------------------------------------------------------------
# Orchestration
# --------------------------------------------------------------------------

@dataclass
class Ingestor:
    con: duckdb.DuckDBPyConnection
    cache: Cache
    throttle: Throttle
    fetch_game_list: Callable[[str, str], dict] = fetch_game_list
    fetch_pbp: Callable[[str], dict] = fetch_pbp

    def game_list(self, season: str, season_type: str, refresh: bool = False) -> pd.DataFrame:
        key = ("games", f"{season}_{season_type.replace(' ', '')}")
        raw = None if refresh else self.cache.get(*key)
        if raw is None:
            self.throttle.wait()
            raw = self.fetch_game_list(season, season_type)
            self.cache.put(raw, *key)
        games = games_from_game_list(raw, season, season_type)
        upsert_games(self.con, games)
        log.info("%s %s: %d games", season, season_type, len(games))
        return games

    def pbp_for_game(self, game_id: str, season: str) -> int:
        key = ("pbp", season, game_id)
        raw = self.cache.get(*key)
        if raw is None:
            self.throttle.wait()
            raw = self.fetch_pbp(game_id)
            self.cache.put(raw, *key)
        rows = pbp_rows(raw, game_id)
        replace_pbp(self.con, game_id, rows)
        return len(rows)

    def run(
        self,
        seasons: list[str],
        season_types: list[str],
        limit: int | None = None,
        force: bool = False,
        refresh_games: bool = False,
    ) -> dict[str, int]:
        games = pd.concat(
            [self.game_list(s, t, refresh_games) for s in seasons for t in season_types],
            ignore_index=True,
        )
        done = set() if force else games_with_pbp(self.con)
        todo = games[~games["game_id"].isin(done)]
        log.info("%d games listed, %d already loaded, %d remaining",
                 len(games), len(games) - len(todo), len(todo))
        if limit is not None:
            todo = todo.head(limit)

        stats = {"loaded": 0, "failed": 0}
        for game_id, season in tqdm(todo[["game_id", "season"]].itertuples(index=False),
                                    total=len(todo), unit="game"):
            try:
                self.pbp_for_game(game_id, season)
                stats["loaded"] += 1
            except KeyboardInterrupt:
                raise
            except Exception as e:  # keep going; failures are listed in ingest_failures
                log.error("%s failed: %s", game_id, e)
                record_failure(self.con, game_id, f"{type(e).__name__}: {e}")
                stats["failed"] += 1
        return stats


def score_mismatches(con: duckdb.DuckDBPyConnection) -> pd.DataFrame:
    """Games whose final score from scoring plays disagrees with the box score.

    Uses the last scoring play in action_id order; see the notes on the pbp table.
    """
    return con.execute(f"""
        WITH last_score AS (
            SELECT game_id,
                   arg_max(score_home, action_id) AS pbp_home,
                   arg_max(score_away, action_id) AS pbp_away
            FROM pbp
            WHERE score_home IS NOT NULL
              AND action_type IN {SCORING_ACTION_TYPES}
            GROUP BY game_id
        )
        SELECT g.game_id, g.home_pts, l.pbp_home, g.away_pts, l.pbp_away
        FROM games g JOIN last_score l USING (game_id)
        WHERE g.home_pts <> l.pbp_home OR g.away_pts <> l.pbp_away
    """).df()


def summary(con: duckdb.DuckDBPyConnection) -> pd.DataFrame:
    return con.execute("""
        SELECT g.season, g.season_type,
               count(*) AS games,
               count(p.game_id) AS with_pbp,
               coalesce(sum(p.n), 0)::BIGINT AS actions
        FROM games g
        LEFT JOIN (SELECT game_id, count(*) AS n FROM pbp GROUP BY game_id) p USING (game_id)
        GROUP BY ALL ORDER BY ALL
    """).df()


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--seasons", nargs="+", default=DEFAULT_SEASONS,
                    help="Seasons like 2024-25 (default: %(default)s)")
    ap.add_argument("--season-types", nargs="+", default=["Regular Season"],
                    choices=SEASON_TYPES, help="Default: Regular Season")
    ap.add_argument("--db", type=Path, default=DEFAULT_DB)
    ap.add_argument("--raw-dir", type=Path, default=DEFAULT_RAW)
    ap.add_argument("--pause", type=float, default=0.6,
                    help="Seconds between requests (default: %(default)s)")
    ap.add_argument("--limit", type=int, help="Fetch at most N games (for testing)")
    ap.add_argument("--force", action="store_true",
                    help="Reload play-by-play for games already in the database (uses the cache)")
    ap.add_argument("--refresh-games", action="store_true",
                    help="Re-download game lists instead of using the cache (needed for an in-progress season)")
    args = ap.parse_args(argv)

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    con = connect(args.db)
    ingestor = Ingestor(con, Cache(args.raw_dir), Throttle(args.pause))
    stats = ingestor.run(args.seasons, args.season_types, args.limit, args.force, args.refresh_games)

    log.info("Loaded %d games, %d failed", stats["loaded"], stats["failed"])
    print(summary(con).to_string(index=False))
    bad = score_mismatches(con)
    if len(bad):
        log.warning("%d games where the final play-by-play score differs from the box score:\n%s",
                    len(bad), bad.head(10).to_string(index=False))
    n_fail = con.execute("SELECT count(*) FROM ingest_failures").fetchone()[0]
    if n_fail:
        log.warning("%d games in ingest_failures; rerun the same command to retry them", n_fail)
    con.close()


if __name__ == "__main__":
    main()
