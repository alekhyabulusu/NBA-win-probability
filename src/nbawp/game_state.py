"""Build the ``game_states`` table: one row per play-by-play action with the
game state after that action.

Columns
    game_id, season, seq             identifiers; seq is the play's order within the game
    action_id, action_type, period   from pbp
    seconds_left_period              time left in the current period
    seconds_remaining                time left in the game: regulation time left in
                                     quarters 1-4, time left in the current overtime in OT
    is_overtime
    home_score, away_score           score after the play
    score_diff                       home minus away
    possession                       1 home ball, -1 away ball, 0 unknown
    home_team, away_team
    final_margin, home_win           outcome labels from the games table

Everything uses only the current and earlier plays, never later ones, so the same
rules can run on a live game.

Rules, following the notes on the ``pbp`` table:
- Plays are ordered by action_id.
- Scores are the running sum of each team's points: a made shot adds its
  shot_value (2 or 3), a made free throw adds 1, and the game starts at 0-0. The
  feed's own score_home/score_away columns are not used, because they have
  glitches that a sum is immune to: free throws at the same moment listed out of
  order (29 games), a free throw briefly reporting a reset score such as 1-0
  (3 games), and a stretch of inflated scores (105-100 when it was 53-61, in
  0022200107). Summed points match the box score in all 4,920 games.
- Possession after a play, by the team on the play (``location``: 'h' or 'v'):
    made shot                         -> other team
    missed shot                       -> shooting team (until the rebound)
    rebound (player or team)          -> rebounding team
    turnover                          -> other team
    steal                             -> stealing team (the feed usually logs a
                                         steal as an untyped 'X STEAL' row with
                                         no separate turnover row)
    last free throw of a trip, made   -> other team
    flagrant / clear-path FT, made    -> shooting team (they keep the ball)
    missed free throw                 -> shooting team (until the rebound)
    other free throws                 -> shooting team
    technical free throw              -> no change
    start of a period, jump ball      -> unknown (the feed doesn't say who won the tip)
    anything else                     -> no change

Usage::

    python -m nbawp.game_state
"""

from __future__ import annotations

import argparse
import logging
from pathlib import Path

import duckdb
import pandas as pd

from nbawp.ingest import DEFAULT_DB

log = logging.getLogger("nbawp.game_state")

REGULATION_PERIODS = 4
PERIOD_SECONDS = 12 * 60
OVERTIME_SECONDS = 5 * 60

# Possession effect of a single play, from its own fields only:
# 'h' / 'v' = that side has the ball, 'unknown' = reset, NULL = no change.
_POSSESSION_EFFECT = """
    CASE
        WHEN action_type = 'period' AND sub_type = 'start' THEN 'unknown'
        WHEN action_type = 'Jump Ball' THEN 'unknown'
        WHEN location NOT IN ('h', 'v') THEN NULL
        WHEN action_type = 'Made Shot' THEN other_side
        WHEN action_type = 'Missed Shot' THEN location
        WHEN action_type = 'Rebound' THEN location
        WHEN action_type = 'Turnover' THEN other_side
        WHEN action_type = '' AND description LIKE '%STEAL (%' THEN location
        WHEN action_type = 'Free Throw' THEN
            CASE
                WHEN sub_type ILIKE '%Technical%' THEN NULL
                WHEN description LIKE 'MISS %' THEN location
                WHEN sub_type ILIKE '%Flagrant%' OR sub_type ILIKE '%Clear Path%' THEN location
                WHEN sub_type ILIKE '%1 of 1' OR sub_type ILIKE '%2 of 2'
                  OR sub_type ILIKE '%3 of 3' THEN other_side
                ELSE location
            END
        ELSE NULL
    END
"""

# Points scored on a single play, from its own fields only.
_POINTS = """
    CASE
        WHEN action_type = 'Made Shot' THEN coalesce(shot_value, 0)
        WHEN action_type = 'Free Throw' AND description NOT LIKE 'MISS %' THEN 1
        ELSE 0
    END
"""

BUILD_SQL = f"""
CREATE OR REPLACE TABLE game_states AS
WITH plays AS (
    SELECT
        p.*,
        CASE p.location WHEN 'h' THEN 'v' WHEN 'v' THEN 'h' END AS other_side,
        coalesce(TRY_CAST(regexp_extract(p.clock, 'PT(\\d+)M', 1) AS INTEGER), 0) * 60
          + coalesce(TRY_CAST(regexp_extract(p.clock, 'M([\\d.]+)S', 1) AS DOUBLE), 0)
          AS seconds_left_period
    FROM pbp p
),
effects AS (
    SELECT *,
        {_POSSESSION_EFFECT} AS possession_effect,
        CASE WHEN location = 'h' THEN {_POINTS} ELSE 0 END AS points_home,
        CASE WHEN location = 'v' THEN {_POINTS} ELSE 0 END AS points_away
    FROM plays
),
carried AS (
    SELECT *,
        row_number() OVER w AS seq,
        last_value(possession_effect IGNORE NULLS) OVER w AS possession_side,
        sum(points_home) OVER w AS home_score,
        sum(points_away) OVER w AS away_score
    FROM effects
    WINDOW w AS (PARTITION BY game_id ORDER BY action_id, action_number
                 ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW)
)
SELECT
    c.game_id,
    g.season,
    c.seq::INTEGER AS seq,
    c.action_id,
    c.action_type,
    c.period,
    c.seconds_left_period,
    CASE WHEN c.period <= {REGULATION_PERIODS}
         THEN ({REGULATION_PERIODS} - c.period) * {PERIOD_SECONDS} + c.seconds_left_period
         ELSE c.seconds_left_period
    END AS seconds_remaining,
    c.period > {REGULATION_PERIODS} AS is_overtime,
    c.home_score::INTEGER AS home_score,
    c.away_score::INTEGER AS away_score,
    (c.home_score - c.away_score)::INTEGER AS score_diff,
    (CASE c.possession_side WHEN 'h' THEN 1 WHEN 'v' THEN -1 ELSE 0 END)::TINYINT AS possession,
    g.home_team,
    g.away_team,
    g.home_pts - g.away_pts AS final_margin,
    g.home_win
FROM carried c
JOIN games g USING (game_id)
ORDER BY c.game_id, c.seq
"""


def build_game_states(con: duckdb.DuckDBPyConnection) -> int:
    con.execute(BUILD_SQL)
    return con.execute("SELECT count(*) FROM game_states").fetchone()[0]


# --------------------------------------------------------------------------
# Checks
# --------------------------------------------------------------------------

def final_score_mismatches(con: duckdb.DuckDBPyConnection) -> pd.DataFrame:
    """Games whose last game state doesn't match the box score."""
    return con.execute("""
        SELECT s.game_id, s.home_score, g.home_pts, s.away_score, g.away_pts
        FROM (SELECT game_id, arg_max(home_score, seq) AS home_score,
                     arg_max(away_score, seq) AS away_score
              FROM game_states GROUP BY game_id) s
        JOIN games g USING (game_id)
        WHERE s.home_score <> g.home_pts OR s.away_score <> g.away_pts
    """).df()


def possession_agreement(con: duckdb.DuckDBPyConnection) -> pd.DataFrame:
    """Check possession just before each shot attempt and turnover.

    Only the team with the ball can shoot or turn it over, so the possession in the
    state right before such a play should be that play's team. Returns the number
    of plays checked, the agreement rate where possession was known, and the share
    where it was unknown.
    """
    return con.execute("""
        WITH x AS (
            SELECT s.action_type,
                   CASE p.location WHEN 'h' THEN 1 WHEN 'v' THEN -1 END AS side,
                   lag(s.possession) OVER (PARTITION BY s.game_id ORDER BY s.seq) AS before
            FROM game_states s
            JOIN pbp p USING (game_id, action_id)
        )
        SELECT
            count(*) AS plays_checked,
            avg(CASE WHEN before <> 0 THEN (before = side)::INT END) AS agreement,
            avg((before = 0)::INT) AS unknown_share
        FROM x
        WHERE action_type IN ('Made Shot', 'Missed Shot', 'Turnover')
          AND side IS NOT NULL AND before IS NOT NULL
    """).df()


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(description="Build the game_states table from pbp.")
    ap.add_argument("--db", type=Path, default=DEFAULT_DB)
    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")

    con = duckdb.connect(str(args.db))
    n = build_game_states(con)
    log.info("game_states: %d rows", n)

    bad = final_score_mismatches(con)
    if len(bad):
        log.warning("%d games whose final state differs from the box score:\n%s",
                    len(bad), bad.head(10).to_string(index=False))
    agree = possession_agreement(con).iloc[0]
    log.info("Possession before %d shots and turnovers: %.2f%% correct where known, "
             "%.1f%% unknown", agree["plays_checked"], 100 * agree["agreement"],
             100 * agree["unknown_share"])
    con.close()


if __name__ == "__main__":
    main()
