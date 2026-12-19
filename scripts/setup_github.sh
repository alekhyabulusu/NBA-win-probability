#!/usr/bin/env bash
# Create labels, six weekly milestones and one issue per roadmap task on GitHub.
# Usage: scripts/setup_github.sh [YYYY-MM-DD first-week-end]   (default 2026-12-27)
# Safe to rerun: existing labels and milestones are reused, and issues whose
# title already exists are skipped.
set -euo pipefail

REPO="$(gh repo view --json nameWithOwner -q .nameWithOwner)"
FIRST_DUE="${1:-2026-12-27}"

# ---- Labels ----
label() { gh label create "$1" --color "$2" --description "$3" --force >/dev/null; }
label data   "1f77b4" "Ingestion, parsing, storage"
label model  "9467bd" "Modelling and evaluation"
label web    "2ca02c" "Next.js app and API routes"
label infra  "ff7f0e" "Deployment, databases, scheduled jobs"
label docs   "7f7f7f" "README, model card, writing"

# ---- Milestones ----
declare -a MS_TITLES=(
  "Week 1: Data foundation"
  "Week 2: Baselines and evaluation"
  "Week 3: Margin-distribution model"
  "Week 4: Live app on Vercel"
  "Week 5: Logging and scoring"
  "Week 6: Polish and launch"
)
declare -a MS_DESCS=(
  "DuckDB database of ~5,000 games and an exploration notebook."
  "First results table in the README."
  "Calibration plots and a model card section in the README."
  "A live public URL."
  "Automated daily record of model vs. market for the rest of the season."
  "Tagged v1.0 release."
)

existing_ms="$(gh api "repos/$REPO/milestones?state=all&per_page=100" -q '.[].title')"
for i in "${!MS_TITLES[@]}"; do
  t="${MS_TITLES[$i]}"
  if ! grep -qxF "$t" <<<"$existing_ms"; then
    due="$(date -j -v+"$((i * 7))"d -f %Y-%m-%d "$FIRST_DUE" +%Y-%m-%dT23:59:59Z 2>/dev/null \
          || date -d "$FIRST_DUE + $((i * 7)) days" +%Y-%m-%dT23:59:59Z)"
    gh api "repos/$REPO/milestones" -f title="$t" -f description="${MS_DESCS[$i]}" -f due_on="$due" >/dev/null
    echo "Milestone: $t (due ${due%%T*})"
  fi
done

# ---- Issues ----
existing_issues="$(gh issue list --state all --limit 500 --json title -q '.[].title')"
issue() { # week label title body
  local ms="${MS_TITLES[$(($1 - 1))]}"
  if grep -qxF "$3" <<<"$existing_issues"; then echo "Skip: $3"; return; fi
  gh issue create --title "$3" --body "$4" --label "$2" --milestone "$ms" >/dev/null
  echo "Issue: $3"
}

# Week 1
issue 1 infra "Repo setup: structure, .gitignore, README, issues and milestones" \
"Folder layout, project .gitignore, README stub, roadmap, and this script to create labels, milestones and issues."
issue 1 data "Ingestion script for game lists and play-by-play" \
"Pull the list of games for the last 3–4 seasons, then fetch play-by-play per game.
- Cache raw responses on disk so reruns skip finished games
- Retries with backoff and a short pause between requests
- Save to DuckDB"
issue 1 data "Run full play-by-play backfill" \
"Run the ingestion end to end locally (likely overnight). Record game counts per season and any games that failed."
issue 1 data "Parse plays into a game-state table" \
"One row per play: score difference (home minus away), seconds remaining, possession, quarter, home team, final outcome."
issue 1 web "Vercel API route for today's live scoreboard" \
"Deploy a tiny route that fetches today's scoreboard, to confirm NBA data endpoints work from Vercel's network."
issue 1 data "Exploration notebook: comeback rates by deficit and time" \
"How often do teams come back from different deficits at different times? Sanity-check the data along the way."

# Week 2
issue 2 model "Season-based train/validation/test split" \
"Train on older seasons, validate and test on the most recent. Never split plays from one game across sets."
issue 2 model "Evaluation module: Brier, log loss, calibration, by game phase" \
"Reusable metrics plus calibration curves, with results broken down by game phase (quarters, last 2 minutes, OT)."
issue 2 model "Baseline A: logistic regression on score difference and time" \
"Include an interaction so the effect of the lead grows as time runs out."
issue 2 model "Pregame Elo ratings for each team" \
"Elo with home advantage and between-season regression to the mean. Store the pregame rating for each game."
issue 2 model "Baselines B and C: Elo only, and game state + Elo" \
"Evaluate both with the evaluation module and add the first results table to the README."

# Week 3
issue 3 model "Define the margin-distribution model" \
"Final margin ~ Normal(mu, sigma^2). mu = current lead + pregame edge × fraction of time remaining + possession effect; sigma^2 grows with time remaining. Write it up for the model card."
issue 3 model "Fit margin-distribution parameters by maximum likelihood" \
"Fit with scipy.optimize on the training seasons, check on validation."
issue 3 model "LightGBM classifier on the same features" \
"Comparison model; same split and evaluation."
issue 3 model "Calibration comparison by game phase" \
"Focus on the last two minutes, where models tend to be overconfident. Plots go in the README."
issue 3 model "Export fitted parameters to params.json" \
"Write models/params.json for the TypeScript port, plus a few reference inputs and outputs for the parity test."

# Week 4
issue 4 web "Scaffold and deploy the Next.js app" \
"Next.js in web/, connected to Vercel."
issue 4 web "Port the model to TypeScript with a parity test" \
"Test that the TS model matches the Python outputs on the exported reference cases."
issue 4 web "API route: live game to win probability with uncertainty band" \
"Take a live game's play-by-play, compute current state, return win probability and band."
issue 4 web "Dashboard: tonight's games with win-probability charts" \
"Each game gets a chart with its uncertainty band (Recharts)."

# Week 5
issue 5 infra "Hosted Postgres with predictions, odds and results tables" \
"Neon or Supabase free tier. Schema and migration script."
issue 5 infra "Poller logging model and market probabilities during games" \
"GitHub Actions or a free GCP VM. Every few minutes during games, log the model probability and the market's implied probability. Remove the vig (normalize so the two sides sum to 1) before comparing."
issue 5 infra "Nightly scoring job and leaderboard" \
"Compute Brier scores for model and market, update a leaderboard page and the README."

# Week 6
issue 6 web "Swing plays, comeback tracker and excitement score" \
"Biggest win-probability swings of the night, comebacks, and an excitement score per game."
issue 6 web "Per-game detail page" \
"Full chart, key plays and model vs. market for one game."
issue 6 docs "Finish README: method, results, architecture diagram, demo GIF" ""
issue 6 docs "Blog post, portfolio entry and LinkedIn post" ""
issue 6 infra "Tag v1.0 release" ""

echo "Done."
