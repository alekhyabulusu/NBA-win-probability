"""Tests for the evaluation metrics."""

import math

import numpy as np
import pandas as pd
import pytest

from nbawp import evaluate as ev


def test_brier_known_values():
    assert ev.brier([1, 0], [1.0, 0.0]) == 0
    assert ev.brier([1, 0], [0.5, 0.5]) == 0.25
    assert ev.brier([1, 0], [0.0, 1.0]) == 1
    assert ev.brier([1, 0], [0.8, 0.4]) == pytest.approx((0.04 + 0.16) / 2)


def test_log_loss_known_values_and_clipping():
    assert ev.log_loss([1, 0], [0.5, 0.5]) == pytest.approx(math.log(2))
    assert ev.log_loss([1], [0.8]) == pytest.approx(-math.log(0.8))
    # A certain miss is large but finite.
    assert math.isfinite(ev.log_loss([1], [0.0]))
    assert ev.log_loss([1], [0.0]) > 30


def test_weights():
    y, p = [1, 0], [1.0, 1.0]  # first right, second maximally wrong
    assert ev.brier(y, p) == 0.5
    assert ev.brier(y, p, weights=[3, 1]) == 0.25


@pytest.mark.parametrize("y,p", [([1, 0], [0.5]), ([1], [1.2]), ([1], [float("nan")]), ([2], [0.5])])
def test_bad_inputs_raise(y, p):
    with pytest.raises(ValueError):
        ev.brier(y, p)


def test_calibration_bins():
    y = [0, 1, 1, 1, 0]
    p = [0.05, 0.15, 0.95, 1.0, 0.9]
    t = ev.calibration(y, p, bins=10)
    assert t.bin_lo.tolist() == [0.0, 0.1, 0.9]  # empty bins dropped; p=1.0 lands in the top bin
    assert t.n.tolist() == [1, 1, 3]
    assert t.observed.tolist() == pytest.approx([0, 1, 2 / 3])
    assert t.mean_p.tolist() == pytest.approx([0.05, 0.15, (0.95 + 1.0 + 0.9) / 3])


def test_ece_zero_when_calibrated_and_known_otherwise():
    # Each bin's observed rate equals its mean probability.
    y = [1, 0, 0, 0, 1, 1, 1, 0]
    p = [0.25] * 4 + [0.75] * 4
    assert ev.ece(y, p, bins=2) == pytest.approx(0)
    # Always 0.9 on a 50/50 outcome: off by 0.4.
    assert ev.ece([1, 0], [0.9, 0.9]) == pytest.approx(0.4)


def test_game_phase():
    period = [1, 2, 3, 4, 4, 4, 5]
    secs = [700, 30, 100, 121, 120, 0, 200]
    ot = [False] * 6 + [True]
    assert ev.game_phase(period, secs, ot).tolist() == [
        "Q1", "Q2", "Q3", "Q4", "Last 2 min", "Last 2 min", "OT"]


def _states():
    # Game A (home win) has 3 Q1 plays, game B (home loss) has 1 Q1 play and 1 OT play.
    return pd.DataFrame({
        "game_id": ["A", "A", "A", "B", "B"],
        "period": [1, 1, 1, 1, 5],
        "seconds_left_period": [600, 500, 400, 600, 100],
        "is_overtime": [False, False, False, False, True],
        "home_win": [True, True, True, False, False],
    })


def test_evaluate_by_phase():
    s = _states()
    p = np.array([1.0, 1.0, 1.0, 1.0, 0.0])  # perfect except game B in Q1
    out = ev.evaluate(s, p).set_index("phase")
    assert out.index.tolist() == ["Q1", "OT", "All"]  # phases without data left out
    assert out.loc["Q1", "n"] == 4 and out.loc["Q1", "games"] == 2
    assert out.loc["Q1", "brier"] == pytest.approx(0.25)
    assert out.loc["OT", "brier"] == 0
    assert out.loc["All", "brier"] == pytest.approx(0.2)


def test_evaluate_game_weight_counts_games_equally():
    s = _states()
    p = np.array([1.0, 1.0, 1.0, 1.0, 0.0])
    out = ev.evaluate(s, p, weight="game").set_index("phase")
    # Q1: game A's three plays together weigh as much as game B's one miss.
    assert out.loc["Q1", "brier"] == pytest.approx(0.5)


def test_evaluate_rejects_length_mismatch_and_bad_weight():
    s = _states()
    with pytest.raises(ValueError):
        ev.evaluate(s, np.full(4, 0.5))
    with pytest.raises(ValueError):
        ev.evaluate(s, np.full(5, 0.5), weight="minute")


def test_compare():
    s = _states()
    out = ev.compare(s, {"coin": np.full(5, 0.5), "perfect": s.home_win.astype(float).to_numpy()})
    assert out.columns.tolist() == ["coin", "perfect"]
    assert (out["coin"] == 0.25).all()
    assert (out["perfect"] == 0).all()


def test_plot_calibration_runs():
    import matplotlib

    matplotlib.use("Agg")
    t = ev.calibration([0, 1, 1, 0], [0.2, 0.7, 0.9, 0.4])
    ax = ev.plot_calibration({"model": t}, title="Test")
    assert len(ax.lines) == 2  # diagonal + one curve
