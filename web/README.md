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
| `GET /api/scoreboard` | Today's games (US Eastern date) from the first NBA source that answers |
| `GET /api/scoreboard?probe=1` | The same, after trying every source; `attempts` shows each one's HTTP status and time |
| `GET /api/scoreboard?source=cdn` or `?source=stats` | Use one source only |

Sources are tried in order: `cdn.nba.com` (the live-data feed), then `stats.nba.com` ScoreboardV3. The response includes `region` (the Vercel region, or `local`) so you can tell where it ran. It returns 502 if no source works. Successful responses are cached at Vercel's edge for 15 seconds.

## Deploy to Vercel

1. On vercel.com, choose **Add New → Project** and import this GitHub repository.
2. Set **Root Directory** to `web`. The framework is detected as Next.js; leave the other settings at their defaults.
3. Deploy. After that, every push to `main` deploys to production, and every PR gets a preview URL.

Then open `https://<your-project>.vercel.app/api/scoreboard?probe=1` to see which NBA sources work from Vercel.
