"""Offline tests for the ingestion pipeline: no network calls."""

import pytest

from nbawp import ingest

HEADERS = ["SEASON_ID", "TEAM_ID", "TEAM_ABBREVIATION", "GAME_ID", "GAME_DATE",
           "MATCHUP", "WL", "PTS"]


def game_list(rows):
    return {"resultSets": [{"name": "LeagueGameFinderResults", "headers": HEADERS, "rowSet": rows}]}


GAME_LIST = game_list([
    # finished game, away row listed first
    ["22024", 2, "NYK", "0022400001", "2024-10-22", "NYK @ BOS", "L", 109],
    ["22024", 1, "BOS", "0022400001", "2024-10-22", "BOS vs. NYK", "W", 132],
    ["22024", 3, "LAL", "0022400002", "2024-10-23", "LAL vs. MIN", "W", 110],
    ["22024", 4, "MIN", "0022400002", "2024-10-23", "MIN @ LAL", "L", 103],
    # neutral site (e.g. Paris): both rows use '@', designated home is after the '@'
    ["22024", 7, "SAS", "0022400004", "2024-10-25", "SAS @ IND", "W", 140],
    ["22024", 8, "IND", "0022400004", "2024-10-25", "SAS @ IND", "L", 110],
    # not finished yet: no result
    ["22024", 5, "DEN", "0022400003", "2024-10-24", "DEN vs. OKC", None, 50],
    ["22024", 6, "OKC", "0022400003", "2024-10-24", "OKC @ DEN", None, 48],
])


def action(n, period=1, clock="PT12M00.00S", home="", away="", **kw):
    base = {"actionNumber": n, "actionId": n, "period": period, "clock": clock,
            "teamId": 0, "teamTricode": "", "location": "", "actionType": "period",
            "subType": "start", "description": "", "scoreHome": home, "scoreAway": away,
            "isFieldGoal": 0, "shotResult": "", "shotValue": 0, "personId": 0,
            "playerName": ""}
    base.update(kw)
    return base


def pbp(game_id, final_home, final_away):
    return {"game": {"gameId": game_id, "actions": [
        action(1),
        action(2, clock="PT11M40.00S", home="2", away="0", teamId=1, teamTricode="BOS",
               location="h", actionType="Made Shot", subType="Layup", isFieldGoal=1,
               shotResult="Made", shotValue=2, personId=99, playerName="Tatum"),
        action(3, clock="PT11M20.00S", teamId=2, teamTricode="NYK", location="v",
               actionType="Missed Shot", isFieldGoal=1, shotResult="Missed", shotValue=3),
        action(4, period=4, clock="PT00M00.00S", home=str(final_home), away=str(final_away),
               subType="end"),
    ]}}


def test_games_from_game_list_pairs_home_and_away():
    games = ingest.games_from_game_list(GAME_LIST, "2024-25", "Regular Season")
    # unfinished game dropped
    assert list(games["game_id"]) == ["0022400001", "0022400002", "0022400004"]
    bos = games.iloc[0]
    assert (bos.home_team, bos.away_team) == ("BOS", "NYK")
    assert (bos.home_pts, bos.away_pts, bool(bos.home_win)) == (132, 109, True)
    assert games.iloc[1].home_team == "LAL"
    neutral = games.iloc[2]
    assert (neutral.home_team, neutral.away_team, bool(neutral.home_win)) == ("IND", "SAS", False)


def test_pbp_rows_converts_blank_scores_to_null():
    rows = ingest.pbp_rows(pbp("0022400001", 132, 109), "0022400001")
    assert list(rows.columns) == ingest.PBP_COLUMNS
    assert rows["score_home"].isna().tolist() == [True, False, True, False]
    assert rows.loc[1, "player_name"] == "Tatum"
    assert rows["team_id"].isna().tolist() == [True, False, False, True]
    assert rows.loc[1, "team_id"] == 1


def test_pbp_rows_drops_duplicate_action_numbers():
    raw = pbp("g", 1, 0)
    raw["game"]["actions"].append(action(4, period=4, home="1", away="0", subType="end"))
    assert len(ingest.pbp_rows(raw, "g")) == 4


class FakeApi:
    def __init__(self, fail=()):
        self.calls = []
        self.fail = set(fail)

    def game_list(self, season, season_type):
        self.calls.append(("list", season, season_type))
        return GAME_LIST

    def pbp(self, game_id):
        self.calls.append(("pbp", game_id))
        if game_id in self.fail:
            raise RuntimeError("boom")
        finals = {"0022400001": (132, 109), "0022400002": (110, 103), "0022400004": (110, 140)}
        return pbp(game_id, *finals[game_id])


@pytest.fixture
def make_ingestor(tmp_path):
    def make(api):
        con = ingest.connect(tmp_path / "test.duckdb")
        return ingest.Ingestor(con, ingest.Cache(tmp_path / "raw"), ingest.Throttle(0),
                               fetch_game_list=api.game_list, fetch_pbp=api.pbp)
    return make


def test_run_loads_games_and_pbp(make_ingestor):
    api = FakeApi()
    ing = make_ingestor(api)
    stats = ing.run(["2024-25"], ["Regular Season"])
    assert stats == {"loaded": 3, "failed": 0}
    con = ing.con
    assert con.execute("SELECT count(*) FROM games").fetchone()[0] == 3
    assert con.execute("SELECT count(*) FROM pbp").fetchone()[0] == 12
    assert ingest.score_mismatches(con).empty


def test_rerun_skips_loaded_games_and_uses_cache(make_ingestor):
    api = FakeApi()
    ing = make_ingestor(api)
    ing.run(["2024-25"], ["Regular Season"])
    n_calls = len(api.calls)

    stats = ing.run(["2024-25"], ["Regular Season"])
    assert stats == {"loaded": 0, "failed": 0}
    assert len(api.calls) == n_calls  # game list came from cache, pbp skipped

    stats = ing.run(["2024-25"], ["Regular Season"], force=True)
    assert stats["loaded"] == 3
    assert len(api.calls) == n_calls  # forced reload still reads pbp from cache
    assert ing.con.execute("SELECT count(*) FROM pbp").fetchone()[0] == 12  # no duplicates


def test_failures_are_recorded_then_cleared_on_retry(make_ingestor):
    ing = make_ingestor(FakeApi(fail={"0022400002"}))
    assert ing.run(["2024-25"], ["Regular Season"]) == {"loaded": 2, "failed": 1}
    assert ing.con.execute("SELECT game_id FROM ingest_failures").fetchall() == [("0022400002",)]

    ing.fetch_pbp = FakeApi().pbp
    assert ing.run(["2024-25"], ["Regular Season"]) == {"loaded": 1, "failed": 0}
    assert ing.con.execute("SELECT count(*) FROM ingest_failures").fetchone()[0] == 0


def test_limit(make_ingestor):
    ing = make_ingestor(FakeApi())
    assert ing.run(["2024-25"], ["Regular Season"], limit=1)["loaded"] == 1


def test_score_mismatch_detected(make_ingestor):
    api = FakeApi()
    real = api.pbp
    api.pbp = lambda gid: pbp(gid, 1, 0) if gid == "0022400002" else real(gid)
    ing = make_ingestor(api)
    ing.run(["2024-25"], ["Regular Season"])
    assert list(ingest.score_mismatches(ing.con)["game_id"]) == ["0022400002"]
