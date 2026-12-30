"""Tests for the season-based split."""

import datetime as dt

import duckdb
import pandas as pd
import pytest

from nbawp import ingest, splits

SEASON_GAMES = {"2022-23": "g1", "2023-24": "g2", "2024-25": "g3", "2025-26": "g4", "2026-27": "g5"}


@pytest.fixture
def con(tmp_path):
    con = ingest.connect(tmp_path / "s.duckdb")
    ingest.upsert_games(con, pd.DataFrame([{
        "game_id": gid, "season": season, "season_type": "Regular Season",
        "game_date": dt.date(2024, 1, 1), "home_team_id": 1, "home_team": "BOS",
        "away_team_id": 2, "away_team": "NYK", "home_pts": 100, "away_pts": 90, "home_win": True,
    } for season, gid in SEASON_GAMES.items()]))
    # Minimal game_states: two regulation rows and one overtime row per game.
    con.execute("""
        CREATE TABLE game_states AS
        SELECT g.game_id, g.season, s.seq, s.is_overtime, s.score_diff, 0.0 AS seconds_remaining,
               g.home_win
        FROM games g
        CROSS JOIN (VALUES (1, false, 0), (2, false, 3), (3, true, 5)) s(seq, is_overtime, score_diff)
    """)
    return con


def test_every_season_is_in_exactly_one_split():
    seasons = [s for group in splits.SPLITS.values() for s in group]
    assert len(seasons) == len(set(seasons))


def test_split_order_follows_time():
    # Training seasons come before validation, which comes before test.
    assert max(splits.SPLITS["train"]) < min(splits.SPLITS["validation"])
    assert max(splits.SPLITS["validation"]) < min(splits.SPLITS["test"])


def test_split_of():
    assert splits.split_of("2022-23") == "train"
    assert splits.split_of("2024-25") == "validation"
    assert splits.split_of("2025-26") == "test"
    assert splits.split_of("2026-27") is None


def test_split_case_sql_matches_split_of():
    rows = duckdb.sql(
        f"SELECT season, {splits.split_case_sql()} AS split "
        f"FROM (VALUES {', '.join(f'({s!r})' for s in SEASON_GAMES)}) t(season)"
    ).fetchall()
    assert rows == [(s, splits.split_of(s)) for s in SEASON_GAMES]


def test_load_split_keeps_whole_games_in_one_split(con):
    seen = {}
    for name in splits.SPLIT_NAMES:
        df = splits.load_split(con, name)
        for gid in df["game_id"].unique():
            assert gid not in seen, f"{gid} in both {seen.get(gid)} and {name}"
            seen[gid] = name
        assert (df.groupby("game_id").size() == 3).all()  # every row of each game
    assert seen == {"g1": "train", "g2": "train", "g3": "validation", "g4": "test"}  # g5 unassigned


def test_load_split_columns_and_regulation_only(con):
    df = splits.load_split(con, "validation", columns=["score_diff"], regulation_only=True)
    assert list(df.columns) == ["game_id", "score_diff"]
    assert df["score_diff"].tolist() == [0, 3]


def test_split_game_ids(con):
    assert splits.split_game_ids(con, "train") == ["g1", "g2"]


def test_unknown_split_raises(con):
    with pytest.raises(ValueError, match="unknown split"):
        splits.load_split(con, "holdout")


def test_summary_counts(con):
    s = splits.summary(con).set_index("split")
    assert s.loc["train", "games"] == 2
    assert s.loc["test", "states"] == 3
    assert s.loc["(unassigned)", "seasons"] == "2026-27"
