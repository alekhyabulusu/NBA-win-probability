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

## Results

_Coming in Week 2._

| Model | Brier | Log loss |
|-------|-------|----------|
| Logistic (score + time) | – | – |
| Elo only | – | – |
| Logistic + Elo | – | – |
| Margin distribution | – | – |
| LightGBM | – | – |

## License

MIT. See [LICENSE](LICENSE).
