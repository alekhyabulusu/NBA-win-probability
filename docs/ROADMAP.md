# Roadmap

Six weeks at roughly 10–15 hours a week. Each item is sized as about one GitHub issue or pull request; each week is a milestone.

## Week 1: Data foundation
- [ ] Repo setup: folder structure, `.gitignore`, README stub, issues and milestones
- [ ] Ingestion script: game lists for the last 3–4 seasons, play-by-play per game with caching, retries and rate limiting, saved to DuckDB
- [ ] Full local backfill (overnight)
- [ ] Parse plays into a game-state table: score difference, seconds remaining, possession, quarter, home team
- [ ] Tiny Vercel API route fetching today's live scoreboard (confirms NBA data works from the cloud)
- [ ] Exploration notebook: comeback rates by deficit and time remaining

**Deliverable:** a DuckDB database of ~5,000 games and an exploration notebook.

## Week 2: Baselines and evaluation
- [ ] Season-based train/validation/test split (never split a game across sets)
- [ ] Evaluation module: Brier score, log loss, calibration curves, results by game phase
- [ ] Baseline A: logistic regression on score difference and time remaining
- [ ] Pregame Elo ratings for each team
- [ ] Baseline B (Elo only) and Baseline C (logistic regression on game state + Elo)

**Deliverable:** first results table in the README.

## Week 3: The margin-distribution model
- [ ] Define the model: normal final margin; mean = lead + pregame edge × time fraction + possession effect; variance grows with time remaining
- [ ] Fit parameters by maximum likelihood with SciPy
- [ ] LightGBM classifier on the same features for comparison
- [ ] Calibration by game phase, especially the last two minutes
- [ ] Export fitted parameters to `models/params.json`

**Deliverable:** calibration plots and a model card section in the README.

## Week 4: Live app on Vercel
- [ ] Scaffold and deploy the Next.js app in `web/`
- [ ] Port the model to TypeScript, with a parity test against the Python outputs
- [ ] API route: live play-by-play → current state → win probability with uncertainty band
- [ ] Dashboard: tonight's games, each with a win-probability chart and band (Recharts)

**Deliverable:** a live public URL.

## Week 5: Logging and scoring
- [ ] Hosted Postgres (Neon or Supabase) with tables for predictions, odds and results
- [ ] Poller (GitHub Actions or a free GCP VM) logging model and market probabilities every few minutes during games; remove the vig before comparing
- [ ] Nightly scoring job: Brier scores for model and market, leaderboard page, README update

**Deliverable:** an automated daily record of model vs. market for the rest of the season.

## Week 6: Polish and launch
- [ ] Fun features: biggest swing plays, comeback tracker, excitement score
- [ ] Per-game detail page
- [ ] Finish the README: method, results, architecture diagram, demo GIF
- [ ] Blog post, portfolio entry, LinkedIn post

**Deliverable:** a tagged v1.0 release.
