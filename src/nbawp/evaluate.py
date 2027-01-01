"""Evaluation metrics shared by every model.

A model is scored on its predicted probability that the home team wins, one per
game state, against the final result. Everything here takes plain arrays so any
model can use it:

    brier        mean squared error of the probability (lower is better; 0.25 is a coin flip)
    log_loss     mean negative log-likelihood (punishes confident misses hard)
    calibration  binned predicted vs observed win rate, for reliability plots
    ece          expected calibration error: the bin-weighted gap in that table

``evaluate`` reports all of them for the whole split and by game phase, since a
model can look good overall because most plays are early, when the answer is
close to the pregame rate, and still be wrong at the end, where it matters.

Phases (from period and clock):

    Q1, Q2, Q3   regulation quarters
    Q4           fourth quarter before the last 2 minutes
    Last 2 min   final 2:00 of the fourth quarter
    OT           any overtime period

Rows are game states (one per play), so by default games with more plays and
stretches with more plays count more. Pass ``weight="game"`` to give every game
the same total weight within each phase.

Usage::

    from nbawp.evaluate import evaluate
    evaluate(val, p)              # val: game_id, period, seconds_left_period, is_overtime, home_win

    python -m nbawp.evaluate      # reference scores of a constant home-win rate
"""

from __future__ import annotations

import argparse
from collections.abc import Mapping
from pathlib import Path

import duckdb
import numpy as np
import pandas as pd

from nbawp.ingest import DEFAULT_DB

EPS = 1e-15
LAST_MINUTES_SECONDS = 120
PHASES = ("Q1", "Q2", "Q3", "Q4", "Last 2 min", "OT")
EVAL_COLUMNS = ["period", "seconds_left_period", "is_overtime", "home_win"]


def _arrays(y, p, weights=None):
    y = np.asarray(y, dtype=float)
    p = np.asarray(p, dtype=float)
    if y.shape != p.shape:
        raise ValueError(f"y and p have different shapes: {y.shape} vs {p.shape}")
    if np.isnan(p).any():
        raise ValueError("p contains NaN")
    if ((p < 0) | (p > 1)).any():
        raise ValueError("p must be between 0 and 1")
    if not np.isin(y, (0.0, 1.0)).all():
        raise ValueError("y must be 0/1")
    w = np.ones_like(p) if weights is None else np.asarray(weights, dtype=float)
    return y, p, w


def brier(y, p, weights=None) -> float:
    """Mean squared error between the probability and the 0/1 outcome."""
    y, p, w = _arrays(y, p, weights)
    return float(np.average((p - y) ** 2, weights=w))


def log_loss(y, p, weights=None) -> float:
    """Mean negative log-likelihood, with p clipped away from 0 and 1."""
    y, p, w = _arrays(y, p, weights)
    p = np.clip(p, EPS, 1 - EPS)
    return float(np.average(-(y * np.log(p) + (1 - y) * np.log(1 - p)), weights=w))


def calibration(y, p, bins: int = 10, weights=None) -> pd.DataFrame:
    """Predicted vs observed rate in equal-width probability bins.

    Columns: bin_lo, bin_hi, n (rows), weight, mean_p, observed, gap (observed - mean_p).
    Empty bins are dropped.
    """
    y, p, w = _arrays(y, p, weights)
    edges = np.linspace(0, 1, bins + 1)
    idx = np.clip(np.digitize(p, edges[1:-1]), 0, bins - 1)
    df = pd.DataFrame({"bin": idx, "y": y, "p": p, "w": w})
    df["wy"], df["wp"] = df.w * df.y, df.w * df.p
    g = df.groupby("bin").agg(n=("y", "size"), weight=("w", "sum"), wy=("wy", "sum"), wp=("wp", "sum"))
    g = g[g.weight > 0]
    out = pd.DataFrame({
        "bin_lo": edges[g.index],
        "bin_hi": edges[g.index + 1],
        "n": g.n.to_numpy(),
        "weight": g.weight.to_numpy(),
        "mean_p": (g.wp / g.weight).to_numpy(),
        "observed": (g.wy / g.weight).to_numpy(),
    })
    out["gap"] = out.observed - out.mean_p
    return out


def ece(y, p, bins: int = 10, weights=None) -> float:
    """Expected calibration error: weighted mean of |observed - predicted| over bins."""
    t = calibration(y, p, bins=bins, weights=weights)
    return float(np.average(t.gap.abs(), weights=t.weight))


def game_phase(period, seconds_left_period, is_overtime) -> np.ndarray:
    """Label each state with its phase (see module docstring)."""
    period = np.asarray(period)
    secs = np.asarray(seconds_left_period, dtype=float)
    ot = np.asarray(is_overtime, dtype=bool)
    return np.select(
        [ot, (period == 4) & (secs <= LAST_MINUTES_SECONDS), period == 4, period == 3, period == 2],
        ["OT", "Last 2 min", "Q4", "Q3", "Q2"],
        default="Q1",
    )


def _game_weights(game_id) -> np.ndarray:
    """1 / (rows of that game), so every game has the same total weight."""
    g = pd.Series(np.asarray(game_id))
    return 1.0 / g.map(g.value_counts()).to_numpy()


def _scores(y, p, w, bins) -> dict:
    return {
        "brier": brier(y, p, w),
        "log_loss": log_loss(y, p, w),
        "ece": ece(y, p, bins=bins, weights=w),
    }


def evaluate(states: pd.DataFrame, p, *, weight: str = "play", bins: int = 10) -> pd.DataFrame:
    """Brier, log loss and ECE overall and per phase.

    ``states`` needs period, seconds_left_period, is_overtime and home_win (plus
    game_id for ``weight="game"``); ``p`` is the home win probability per row.
    Returns one row per phase that has data, then "All", with n (states) and games.
    """
    if weight not in ("play", "game"):
        raise ValueError("weight must be 'play' or 'game'")
    p = np.asarray(p, dtype=float)
    if len(p) != len(states):
        raise ValueError(f"{len(p)} probabilities for {len(states)} states")
    y = states["home_win"].astype(float).to_numpy()
    phase = game_phase(states["period"], states["seconds_left_period"], states["is_overtime"])
    games = states["game_id"].to_numpy() if "game_id" in states else None

    rows = []
    for name in (*PHASES, "All"):
        mask = np.ones(len(p), bool) if name == "All" else phase == name
        if not mask.any():
            continue
        w = None
        if weight == "game":
            if games is None:
                raise ValueError("weight='game' needs a game_id column")
            w = _game_weights(games[mask])
        row = {"phase": name, "n": int(mask.sum())}
        if games is not None:
            row["games"] = int(pd.unique(games[mask]).size)
        row.update(_scores(y[mask], p[mask], w, bins))
        rows.append(row)
    return pd.DataFrame(rows)


def compare(states: pd.DataFrame, predictions: Mapping[str, np.ndarray], *, metric: str = "brier",
            weight: str = "play", bins: int = 10) -> pd.DataFrame:
    """One metric for several models side by side: phases as rows, models as columns."""
    cols = {name: evaluate(states, p, weight=weight, bins=bins).set_index("phase")[metric]
            for name, p in predictions.items()}
    return pd.DataFrame(cols)


def plot_calibration(curves: Mapping[str, pd.DataFrame], ax=None, title: str | None = None):
    """Reliability diagram for one or more calibration tables (from ``calibration``)."""
    import matplotlib.pyplot as plt

    colors = ["#257de0", "#f47230", "#00b894", "#f2a600"]
    markers = ["o", "s", "^", "D"]
    if len(curves) > len(colors):
        raise ValueError(f"at most {len(colors)} curves per plot")
    if ax is None:
        _, ax = plt.subplots(figsize=(5, 5))
    ax.plot([0, 1], [0, 1], color="#c2c2c2", lw=1, ls="--", label="Perfect calibration")
    for (name, t), c, m in zip(curves.items(), colors, markers):
        ax.plot(t.mean_p, t.observed, color=c, lw=2, marker=m, ms=7,
                markeredgecolor="white", markeredgewidth=1.5, label=name)
    ax.set(xlim=(0, 1), ylim=(0, 1), xlabel="Predicted home win probability",
           ylabel="Observed home win rate", aspect="equal")
    ax.grid(color="#e7e7e7", lw=0.8)
    ax.set_axisbelow(True)
    for side in ("top", "right"):
        ax.spines[side].set_visible(False)
    for side in ("left", "bottom"):
        ax.spines[side].set_color("#c2c2c2")
    ax.tick_params(colors="#666666")
    ax.xaxis.label.set_color("#191919")
    ax.yaxis.label.set_color("#191919")
    if title:
        ax.set_title(title, color="#191919", loc="left")
    ax.legend(frameon=False, labelcolor="#191919")
    return ax


def main(argv: list[str] | None = None) -> None:
    from nbawp.splits import SPLITS, load_split

    ap = argparse.ArgumentParser(description="Score a constant home-win rate as a reference floor.")
    ap.add_argument("--db", type=Path, default=DEFAULT_DB)
    ap.add_argument("--split", default="validation")
    ap.add_argument("--weight", choices=["play", "game"], default="play")
    args = ap.parse_args(argv)

    con = duckdb.connect(str(args.db), read_only=True)
    seasons = list(SPLITS["train"])
    train_rate = con.execute(
        f"SELECT avg(home_win::INT) FROM games WHERE season IN ({', '.join('?' * len(seasons))})"
        " AND game_id IN (SELECT DISTINCT game_id FROM game_states)",
        seasons,
    ).fetchone()[0]
    states = load_split(con, args.split, columns=EVAL_COLUMNS)
    p = np.full(len(states), train_rate)
    print(f"Constant p = {train_rate:.3f} (train home win rate) on {args.split}, weight={args.weight}\n")
    with pd.option_context("display.float_format", "{:.4f}".format):
        print(evaluate(states, p, weight=args.weight).to_string(index=False))


if __name__ == "__main__":
    main()
