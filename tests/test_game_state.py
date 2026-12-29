"""Tests for building game_states from pbp: clock, scores and possession rules."""

import datetime as dt

import pandas as pd
import pytest

from nbawp import game_state, ingest

GAME = "0022400001"
HOME, AWAY = 1, -1


def act(n, action_type="", loc="", period=1, clock="PT12M00.00S", sub="", desc="",
        home=None, away=None, action_id=None, value=0):
    return {"actionNumber": n, "actionId": action_id or n, "period": period, "clock": clock,
            "teamId": 0, "teamTricode": "", "location": loc, "actionType": action_type,
            "subType": sub, "description": desc,
            "scoreHome": "" if home is None else str(home),
            "scoreAway": "" if away is None else str(away),
            "isFieldGoal": 0, "shotResult": "", "shotValue": value, "personId": 0, "playerName": ""}


def build_con(tmp_path, actions, home_pts=100, away_pts=90):
    con = ingest.connect(tmp_path / "gs.duckdb")
    ingest.upsert_games(con, pd.DataFrame([{
        "game_id": GAME, "season": "2024-25", "season_type": "Regular Season",
        "game_date": dt.date(2024, 10, 22), "home_team_id": 1, "home_team": "BOS",
        "away_team_id": 2, "away_team": "NYK", "home_pts": home_pts, "away_pts": away_pts,
        "home_win": home_pts > away_pts}]))
    ingest.replace_pbp(con, GAME, ingest.pbp_rows({"game": {"actions": actions}}, GAME))
    game_state.build_game_states(con)
    return con


def build(tmp_path, actions, **kw):
    return build_con(tmp_path, actions, **kw).execute(
        "SELECT * FROM game_states ORDER BY seq").df()


def test_clock_and_seconds_remaining(tmp_path):
    s = build(tmp_path, [
        act(1, "period", sub="start"),
        act(2, "Rebound", "h", clock="PT11M43.00S"),
        act(3, "Rebound", "h", period=4, clock="PT00M05.40S"),
        act(4, "Rebound", "h", period=5, clock="PT04M00.00S"),
    ])
    assert s["seconds_remaining"].tolist() == [2880, 2863, 5.4, 240]
    assert s["seconds_left_period"].tolist() == [720, 703, 5.4, 240]
    assert s["is_overtime"].tolist() == [False, False, False, True]


def test_scores_are_summed_points_and_ignore_feed_scores(tmp_path):
    con = build_con(tmp_path, [
        act(1, "period", sub="start"),
        act(2, "Made Shot", "h", value=3, home=3, away=0),
        # replay review logged late with an old score
        act(900, "Instant Replay", action_id=3, home=0, away=0),
        act(4, "Free Throw", "v", sub="Free Throw 1 of 2", desc="MISS Brunson Free Throw 1 of 2"),
        # a player named Missi: a made free throw, not a miss
        act(5, "Free Throw", "v", sub="Free Throw 2 of 2", desc="Missi Free Throw 2 of 2 (1 PTS)",
            home=3, away=1),
        # feed glitch: a made shot reporting an inflated score
        act(6, "Made Shot", "v", value=2, home=105, away=100),
        # feed glitch: a free throw reporting a reset score
        act(7, "Free Throw", "h", sub="Free Throw 1 of 1", desc="Tatum Free Throw 1 of 1",
            home=1, away=0),
        # end-of-period row with a stale score
        act(8, "period", sub="end", home=60, away=55),
    ], home_pts=4, away_pts=3)
    s = con.execute("SELECT * FROM game_states ORDER BY seq").df()
    assert s["action_id"].tolist() == [1, 2, 3, 4, 5, 6, 7, 8]
    assert s["home_score"].tolist() == [0, 3, 3, 3, 3, 3, 4, 4]
    assert s["away_score"].tolist() == [0, 0, 0, 0, 1, 3, 3, 3]
    assert s["score_diff"].tolist() == [0, 3, 3, 3, 2, 0, 1, 1]
    assert game_state.final_score_mismatches(con).empty


@pytest.mark.parametrize("actions, expected", [
    ([act(2, "Made Shot", "h")], AWAY),
    ([act(2, "Missed Shot", "h")], HOME),
    ([act(2, "Missed Shot", "h"), act(3, "Rebound", "v")], AWAY),   # team or player rebound
    ([act(2, "Rebound", "h"), act(3, "Turnover", "h")], AWAY),
    ([act(2, "Rebound", "h"), act(3, "", "v", desc="Hart STEAL (1 STL)")], AWAY),
    ([act(2, "Rebound", "h"), act(3, "", "v", desc="Robinson BLOCK (1 BLK)")], HOME),
    ([act(2, "Free Throw", "h", sub="Free Throw 1 of 2", desc="Tatum Free Throw 1 of 2")], HOME),
    ([act(2, "Free Throw", "h", sub="Free Throw 2 of 2", desc="Tatum Free Throw 2 of 2")], AWAY),
    ([act(2, "Free Throw", "h", sub="Free Throw 1 of 1", desc="Tatum Free Throw 1 of 1")], AWAY),
    ([act(2, "Free Throw", "h", sub="Free Throw 3 of 3", desc="MISS Tatum Free Throw 3 of 3")], HOME),
    ([act(2, "Free Throw", "h", sub="Free Throw Flagrant 2 of 2",
          desc="Tatum Free Throw Flagrant 2 of 2")], HOME),
    ([act(2, "Rebound", "v"), act(3, "Free Throw", "h", sub="Free Throw Technical",
                                  desc="Tatum Free Throw Technical")], AWAY),
    ([act(2, "Rebound", "h"), act(3, "Foul", "v", sub="Personal")], HOME),
    ([act(2, "Rebound", "h"), act(3, "Jump Ball", "h")], 0),
    ([act(2, "Rebound", "h"), act(3, "period", period=2, sub="start")], 0),
])
def test_possession_rules(tmp_path, actions, expected):
    s = build(tmp_path, [act(1, "period", sub="start")] + actions)
    assert s["possession"].iloc[0] == 0          # unknown at tip-off
    assert s["possession"].iloc[-1] == expected


def test_outcome_labels(tmp_path):
    s = build(tmp_path, [act(1, "period", sub="start")], home_pts=99, away_pts=104)
    row = s.iloc[0]
    assert (row.home_team, row.away_team, row.final_margin, bool(row.home_win)) == \
        ("BOS", "NYK", -5, False)
