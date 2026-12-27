import { connection } from "next/server";

import { getScoreboard, type SourceName } from "@/lib/nba/scoreboard";

/**
 * GET /api/scoreboard           today's games from the first NBA source that answers
 * GET /api/scoreboard?probe=1   also try every source and report each attempt
 * GET /api/scoreboard?source=stats   use only one source
 *
 * Responds 502 when no source works, with the attempts showing why.
 */
export async function GET(request: Request) {
  await connection(); // always run at request time, never prerender

  const params = new URL(request.url).searchParams;
  const only = params.get("source");
  const sources: SourceName[] | undefined =
    only === "cdn" || only === "stats" ? [only] : undefined;

  const result = await getScoreboard({ sources, probeAll: params.has("probe") });

  return Response.json(
    { ...result, fetchedAt: new Date().toISOString(), region: process.env.VERCEL_REGION ?? "local" },
    {
      status: result.source ? 200 : 502,
      headers: {
        // Let Vercel's CDN reuse a response for 15 s so visitors don't each hit the NBA.
        "Cache-Control": result.source
          ? "public, s-maxage=15, stale-while-revalidate=30"
          : "no-store",
      },
    },
  );
}
