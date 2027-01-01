"""Tests for baseline A (logistic regression)."""

import json

import numpy as np
import pandas as pd
import pytest

from nbawp import logistic
from nbawp.logistic import FEATURES, LogisticModel


def test_features():
    x = logistic.features([10, -4, 0], [99, 0, 2880])
    assert x.shape == (3, 2)
    assert x[:, 0].tolist() == pytest.approx([1.0, -4.0, 0.0])      # lead / sqrt(t + 1)
    assert x[:, 1].tolist() == pytest.approx([np.sqrt(99 / 2880), 0.0, 1.0])


def test_features_reject_negative_time():
    with pytest.raises(ValueError):
        logistic.features([1], [-1])


def _model():
    return LogisticModel(intercept=0.1, coef=[4.8, 0.15])


def test_lead_matters_more_as_time_runs_out():
    m = _model()
    s = pd.DataFrame({"score_diff": [5, 5, 5], "seconds_remaining": [2880, 720, 30]})
    p = m.predict(s)
    assert p[0] < p[1] < p[2]
    assert p[2] > 0.98


def test_predict_is_symmetric_apart_from_home_edge():
    m = LogisticModel(intercept=0.0, coef=[4.8, 0.0])  # no home edge
    s = pd.DataFrame({"score_diff": [7, -7], "seconds_remaining": [300, 300]})
    p = m.predict(s)
    assert p[0] == pytest.approx(1 - p[1])


def test_save_and_load_round_trip(tmp_path):
    path = tmp_path / "m.json"
    m = LogisticModel(intercept=0.1, coef=[4.8, 0.15], trained_on=["2022-23"], n_train=5)
    m.save(path)
    assert LogisticModel.load(path) == m
    assert json.loads(path.read_text())["features"] == list(FEATURES)


def test_load_rejects_other_features(tmp_path):
    path = tmp_path / "m.json"
    path.write_text(json.dumps({"intercept": 0, "coef": [1], "features": ["score_diff"]}))
    with pytest.raises(ValueError, match="features"):
        LogisticModel.load(path)


def test_fit_recovers_known_coefficients():
    rng = np.random.default_rng(0)
    n = 200_000
    s = pd.DataFrame({
        "score_diff": rng.integers(-20, 21, n),
        "seconds_remaining": rng.uniform(0, 2880, n),
    })
    true = LogisticModel(intercept=0.1, coef=[4.0, 0.3])
    s["home_win"] = rng.random(n) < true.predict(s)
    m = logistic.fit(s, trained_on=["x"])
    assert m.intercept == pytest.approx(0.1, abs=0.05)
    assert m.coef == pytest.approx([4.0, 0.3], abs=0.1)
    assert m.trained_on == ["x"] and m.n_train == n


def test_saved_model_matches_current_features():
    # models/logistic.json is committed; it must load with the current code.
    m = LogisticModel.load()
    assert len(m.coef) == len(FEATURES)
    assert m.coef[0] > 0  # a bigger lead means a higher chance
