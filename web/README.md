# Web app

Next.js app deployed to Vercel. For now it has one API route; the dashboard comes in Week 4.

## Develop

```bash
npm install
npm run dev        # http://localhost:3000
npm test           # Vitest
npm run lint
npm run build
```

## API

| Route | What it returns |
|-------|-----------------|
| `GET /api/scoreboard` | Today's games (US Eastern date) from the first source that answers |
| `GET /api/scoreboard?probe=1` | The same, after trying every source; `attempts` shows each one's HTTP status and time |
| `GET /api/scoreboard?source=espn` (or `cdn`, `stats`) | Use one source only |

Sources are tried in order:

1. `cdn.nba.com`: the NBA's live-data feed.
2. ESPN's public scoreboard API: unofficial, but not blocked from cloud servers.
3. `stats.nba.com` ScoreboardV3: last, because from cloud servers it tends to hang until the 8-second timeout.

The NBA refuses requests from some cloud servers. In production on Vercel, `cdn` returned 403 and `stats` timed out on every call, while a preview deployment in the same region got through. The 403 comes back quickly, so a blocked request falls through to ESPN in well under a second.

Whichever source answers, games have the same shape, with ESPN team abbreviations and IDs mapped to the NBA's (`WSH` becomes `WAS` with ID 1610612764, for example). Two things still differ: `gameId` uses the source's own IDs (ESPN's look like `401910195`), and `statusText` is worded differently. Check `source` before matching games against NBA data.

The response includes `region` (the Vercel region, or `local`) so you can tell where it ran. It returns 502 if no source works. Successful responses are cached at Vercel's edge for 15 seconds.

## Deploy to Vercel

1. On vercel.com, choose **Add New → Project** and import this GitHub repository.
2. Set **Root Directory** to `web`. The framework is detected as Next.js; leave the other settings at their defaults.
3. Deploy. After that, every push to `main` deploys to production, and every PR gets a preview URL.

Then open `https://<your-project>.vercel.app/api/scoreboard?probe=1` to see which NBA sources work from Vercel.
