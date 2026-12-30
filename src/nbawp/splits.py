"""Season-based train / validation / test split.

Whole seasons go to one split, so every play of a game lands in the same set and
nothing about a game can leak from training into evaluation. The order also
matches how the model is used: it is trained on the past and predicts a later
season.

    train       2022-23, 2023-24   fit models here
    validation  2024-25            compare models and tune choices here
    test        2025-26            touch only for the final comparison

Seasons not listed (for example the in-progress 2026-27) get no split and are
left out of everything below.

Usage::

    python -m nbawp.splits          # games, states and outcome rates per split

    from nbawp.splits import load_split
    train = load_split(con, "train", columns=["score_diff", "seconds_remaining", "home_win"])
"""

from __future__ import annotations

import argparse
from pathlib import Path

import duckdb
import pandas as pd

from nbawp.ingest import DEFAULT_DB

SPLITS: dict[str, tuple[str, ...]] = {
    "train": ("2022-23", "2023-24"),
    "validation": ("2024-25",),
    "test": ("2025-26",),
}
SPLIT_NAMES = tuple(SPLITS)


def split_of(season: str) -> str | None:
    """The split a season belongs to, or None if it isn't assigned."""
    for name, seasons in SPLITS.items():
        if season in seasons:
            return name
    return None


def split_case_sql(season_col: str = "season") -> str:
    """SQL expression mapping a season column to its split name (NULL if unassigned)."""
    whens = " ".join(
        f"WHEN {season_col} IN ({', '.join(repr(s) for s in seasons)}) THEN '{name}'"
        for name, seasons in SPLITS.items()
    )
    return f"CASE {whens} END"


def _check_split(split: str) -> None:
    if split not in SPLITS:
        raise ValueError(f"unknown split {split!r}; expected one of {SPLIT_NAMES}")


def load_split(
    con: duckdb.DuckDBPyConnection,
    split: str,
    columns: list[str] | None = None,
    regulation_only: bool = False,
) -> pd.DataFrame:
    """Game states for one split, ordered by game and play.

    ``columns`` picks columns of ``game_states`` (``game_id`` is always included);
    by default all of them. ``regulation_only`` drops overtime rows.
    """
    _check_split(split)
    cols = ["game_id"] + [c for c in (columns or ["*"]) if c != "game_id"]
    select = "*" if "*" in cols else ", ".join(cols)
    where = "WHERE season IN ({})".format(", ".join("?" for _ in SPLITS[split]))
    if regulation_only:
        where += " AND NOT is_overtime"
    return con.execute(
        f"SELECT {select} FROM game_states {where} ORDER BY game_id, seq",
        list(SPLITS[split]),
    ).df()


def split_game_ids(con: duckdb.DuckDBPyConnection, split: str) -> list[str]:
    """Game IDs in one split."""
    _check_split(split)
    placeholders = ", ".join("?" for _ in SPLITS[split])
    return [r[0] for r in con.execute(
        f"SELECT game_id FROM games WHERE season IN ({placeholders}) ORDER BY game_id",
        list(SPLITS[split]),
    ).fetchall()]


def summary(con: duckdb.DuckDBPyConnection) -> pd.DataFrame:
    """Games, states and outcome rates per split, to spot shifts between seasons."""
    return con.execute(f"""
        WITH g AS (
            SELECT coalesce({split_case_sql()}, '(unassigned)') AS split, season, game_id,
                   home_win, home_pts - away_pts AS margin
            FROM games
        ),
        s AS (SELECT game_id, count(*) AS n FROM game_states GROUP BY 1)
        SELECT g.split,
               string_agg(DISTINCT g.season, ', ' ORDER BY g.season) AS seasons,
               count(*) AS games,
               coalesce(sum(s.n), 0)::BIGINT AS states,
               round(avg(g.home_win::INT), 3) AS home_win_rate,
               round(avg(g.margin), 2) AS avg_home_margin,
               round(stddev(g.margin), 2) AS sd_home_margin
        FROM g LEFT JOIN s USING (game_id)
        GROUP BY g.split
        ORDER BY array_position(['train', 'validation', 'test', '(unassigned)'], g.split)
    """).df()


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(description="Show the season-based split.")
    ap.add_argument("--db", type=Path, default=DEFAULT_DB)
    args = ap.parse_args(argv)
    con = duckdb.connect(str(args.db), read_only=True)
    print(summary(con).to_string(index=False))
    con.close()


if __name__ == "__main__":
    main()
