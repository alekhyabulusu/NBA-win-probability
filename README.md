# NBA Win Probability

Live, calibrated win probabilities for NBA games, with uncertainty bands, scored every night against the betting market.

> 🚧 Work in progress. See the [roadmap](docs/ROADMAP.md) for the six-week plan.

## What it does

- **Model:** final margin is modelled as a normal distribution whose mean combines the current lead, the pregame Elo edge scaled by time remaining, and a possession effect. Its variance grows with time remaining. Win probability is `P(margin > 0)`.
- **Live app:** a Next.js dashboard on Vercel showing tonight's games, each with a win-probability chart and uncertainty band.
- **Model vs. market:** a poller logs the model's probability and the vig-free market probability during games, and a nightly job scores both with the Brier score.

## Repository layout

```
data/          raw API cache and processed tables (gitignored; rebuilt by scripts)
docs/          roadmap, model card, architecture notes
models/        exported fitted parameters (params.json)
notebooks/     exploration and evaluation notebooks
scripts/       one-off and scheduled scripts (ingestion, backfill, setup)
src/nbawp/     Python package: ingestion, game-state parsing, models, evaluation
tests/         Python tests
web/           Next.js app deployed to Vercel
```

## Getting started

```bash
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt pytest
pip install -e .
pytest
```

### Ingest games and play-by-play

```bash
python -m nbawp.ingest --limit 25    # quick check
python -m nbawp.ingest               # full backfill: 2022-23 to 2025-26 regular seasons, ~1 hour
```

Data comes from stats.nba.com (LeagueGameFinder for game lists, PlayByPlayV3 for play-by-play). Raw responses are cached as gzipped JSON in `data/raw/`, and tables go to `data/nba.duckdb`:

| Table | Contents |
|-------|----------|
| `games` | one row per finished game: date, home/away teams, final score, `home_win` |
| `pbp` | one row per play-by-play action; scores are only set on scoring plays |
| `ingest_failures` | games whose fetch failed; rerunning the command retries them |

Reruns skip games already loaded. Use `--seasons`, `--season-types Playoffs`, `--force` (reload from cache) and `--refresh-games` (refetch game lists for an in-progress season) as needed; `--help` lists everything.

### Build game states

```bash
python -m nbawp.game_state           # about 2 seconds for 4,920 games
```

This builds the `game_states` table: one row per play with the state after it. That covers score difference (home minus away), seconds remaining, quarter, possession (1 home, -1 away, 0 unknown), the teams, and the final margin and result. It uses only the current and earlier plays, so the same rules work on a live game.

Things the play-by-play feed gets in the way, and how they're handled:
- Plays are ordered by `action_id`; `action_number` puts late-logged plays such as replay reviews out of order.
- Scores are the running sum of each play's points (a made shot's value, or 1 per made free throw). The feed's own running score has glitches: stale scores on replay and end-of-period rows, free throws out of order, brief resets, and one stretch of inflated scores. The summed points match the box score in every game.
- Steals usually appear as untyped "X STEAL" rows with no turnover row, so a steal gives the ball to the stealing team.
- Misses are detected by a leading `MISS ` (capitals and a space), so made free throws by Yves Missi aren't read as misses.

The build checks itself. Final states match the box score in all 4,920 games, and possession is right before 99.93% of shots and turnovers, unknown 2.1% of the time (mostly right after a tip-off).

### Exploration

[notebooks/01_exploration.ipynb](notebooks/01_exploration.ipynb) checks the data and looks at comebacks. Some findings:
- Down 10 at halftime, the trailing team wins 24% of the time; with 5 minutes left, 4%.
- Home court is worth about 2 points.
- The spread of the remaining margin follows √time until the last few minutes, when it stays wider.
- With a minute left and a 1-point lead, having the ball lifts the leader's chance from 54% to 70%.

The notebook is saved with its outputs. To rerun it: `jupyter nbconvert --to notebook --execute --inplace notebooks/01_exploration.ipynb`.

### Train/validation/test split

Every model uses the same split by season, defined once in [src/nbawp/splits.py](src/nbawp/splits.py). Splitting by season (not by row) keeps every play of a game in one split, and later seasons are never used to predict earlier ones.

| Split | Seasons | Games | Game states | Home win rate |
|---|---|---|---|---|
| train | 2022-23, 2023-24 | 2,460 | 1,142,073 | 56.2% |
| validation | 2024-25 | 1,230 | 574,357 | 54.4% |
| test | 2025-26 | 1,230 | 589,262 | 55.4% |

Tune models on validation. Touch test only once, for the final comparison of all models.

```python
import duckdb
from nbawp import splits
con = duckdb.connect("data/nba.duckdb", read_only=True)
train = splits.load_split(con, "train", columns=["seconds_remaining", "score_diff", "possession", "home_win"])
```

`python -m nbawp.splits` prints the table above.

### Evaluation

[src/nbawp/evaluate.py](src/nbawp/evaluate.py) scores any model's home win probabilities the same way: Brier score, log loss, calibration tables and expected calibration error (ECE). It reports them overall and by game phase: Q1, Q2, Q3, Q4 (before the last 2 minutes), the last 2 minutes, and OT. A model can look fine overall because most plays come early and still be wrong late, where it matters.

```python
from nbawp import evaluate as ev
val = splits.load_split(con, "validation", columns=ev.EVAL_COLUMNS + ["score_diff", "seconds_remaining"])
ev.evaluate(val, p)                          # one row per phase, plus "All"
ev.compare(val, {"A": p_a, "B": p_b})        # one metric, models side by side
ev.plot_calibration({"A": ev.calibration(val.home_win, p_a)})
```

Each row is a game state, so games and stretches with more plays count more. `weight="game"` gives every game the same weight instead. `python -m nbawp.evaluate` scores a constant 56.2% (the training home win rate), the floor any model has to beat: Brier 0.2485 and log loss 0.690 on validation.

### Baseline A: logistic regression

[src/nbawp/logistic.py](src/nbawp/logistic.py) predicts from the lead and the time left alone:

```
logit P(home win) = b0 + b1 · lead / √(seconds left + 1) + b2 · √(seconds left / 2880)
```

Dividing the lead by √time makes the same lead count for more as the clock runs down. It beat a plain lead × time interaction on validation, most clearly in the last 2 minutes (Brier 0.046 vs 0.062, ECE 0.011 vs 0.091). The √time term lets home court matter more when more of the game is left.

| Phase | Q1 | Q2 | Q3 | Q4 | Last 2 min | OT | All |
|---|---|---|---|---|---|---|---|
| Brier | 0.232 | 0.197 | 0.149 | 0.095 | 0.046 | 0.143 | 0.165 |
| ECE | 0.020 | 0.022 | 0.017 | 0.010 | 0.011 | 0.028 | 0.014 |

`python -m nbawp.logistic` fits on train, scores validation and writes the coefficients to [models/logistic.json](models/logistic.json). Predicting needs only those three numbers, not scikit-learn.

### Web app

```bash
cd web && npm install && npm run dev
```

`GET /api/scoreboard` returns today's games from `cdn.nba.com`, falling back to ESPN and then `stats.nba.com` when the NBA blocks the request; add `?probe=1` to see which sources answer. See [web/README.md](web/README.md) for the API and Vercel deploy steps.

## Results

Scored on the validation season (2024-25); lower is better. The test season is held back for the final comparison.

| Model | Brier | Log loss |
|-------|-------|----------|
| Constant home-win rate (floor) | 0.2485 | 0.690 |
| Logistic (score + time) | 0.1647 | 0.485 |
| Elo only | – | – |
| Logistic + Elo | – | – |
| Margin distribution | – | – |
| LightGBM | – | – |

## License

MIT. See [LICENSE](LICENSE).
