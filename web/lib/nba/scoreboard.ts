/**
 * Today's NBA scoreboard, from whichever source answers.
 *
 * Sources, tried in order:
 *   cdn   – cdn.nba.com live scoreboard JSON (the NBA's live-data feed)
 *   espn  – ESPN's public scoreboard API (unofficial, but not blocked from cloud servers)
 *   stats – stats.nba.com ScoreboardV3 (needs browser-like headers; often hangs from
 *           cloud servers, so it goes last)
 *
 * The NBA can refuse requests from cloud servers such as Vercel's: in production,
 * cdn returned 403 and stats timed out on every call. A 403 comes back quickly, so
 * falling through cdn to espn costs well under a second.
 *
 * cdn and stats share one response shape; ESPN has its own. Both are normalized to
 * `Game`, with ESPN team abbreviations and IDs mapped to the NBA's. `gameId` stays
 * in the source's own ID space (ESPN IDs look like '401910195'), so check `source`
 * before matching games against NBA data.
 */

import { NBA_TEAM_IDS, nbaTricodeFromEspn } from "./teams";

export type SourceName = "cdn" | "espn" | "stats";

export const DEFAULT_SOURCES: SourceName[] = ["cdn", "espn", "stats"];

export type Team = {
  teamId: number;
  tricode: string;
  name: string;
  score: number;
  wins: number | null;
  losses: number | null;
};

export type Game = {
  gameId: string;
  /** 1 scheduled, 2 live, 3 final */
  status: 1 | 2 | 3;
  statusText: string;
  period: number;
  /** Seconds left in the period, or null when the feed gives no clock */
  clockSeconds: number | null;
  startTimeUTC: string;
  home: Team;
  away: Team;
};

export type Attempt = {
  source: SourceName;
  ok: boolean;
  httpStatus: number | null;
  ms: number;
  error?: string;
};

export type ScoreboardResult = {
  source: SourceName | null;
  gameDate: string | null;
  games: Game[];
  attempts: Attempt[];
};

const USER_AGENT =
  "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/145.0.0.0 Safari/537.36";

const NBA_HEADERS: Record<string, string> = {
  "User-Agent": USER_AGENT,
  Accept: "application/json, text/plain, */*",
  "Accept-Language": "en-US,en;q=0.5",
  Referer: "https://www.nba.com/",
  Origin: "https://www.nba.com",
  Pragma: "no-cache",
  "Cache-Control": "no-cache",
};

const ESPN_HEADERS: Record<string, string> = {
  "User-Agent": USER_AGENT,
  Accept: "application/json",
};

const TIMEOUT_MS = 8000;

/** The NBA's "today" is the US Eastern date. */
export function nbaToday(now: Date = new Date()): string {
  return new Intl.DateTimeFormat("en-CA", {
    timeZone: "America/New_York",
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
  }).format(now);
}

/** `date` is the Eastern date as YYYY-MM-DD; the cdn feed is always "today". */
export function sourceUrl(source: SourceName, date: string): string {
  switch (source) {
    case "cdn":
      return "https://cdn.nba.com/static/json/liveData/scoreboard/todaysScoreboard_00.json";
    case "espn":
      return `https://site.api.espn.com/apis/site/v2/sports/basketball/nba/scoreboard?dates=${date.replaceAll("-", "")}`;
    case "stats":
      return `https://stats.nba.com/stats/scoreboardv3?GameDate=${date}&LeagueID=00`;
  }
}

/** 'PT07M27.00S' -> 447; '' or unparseable -> null */
export function parseClock(clock: unknown): number | null {
  if (typeof clock !== "string") return null;
  const m = /^PT(\d+)M([\d.]+)S$/.exec(clock);
  return m ? Number(m[1]) * 60 + Number(m[2]) : null;
}

/* eslint-disable @typescript-eslint/no-explicit-any -- raw NBA JSON */
function normalizeTeam(t: any): Team {
  return {
    teamId: Number(t?.teamId),
    tricode: String(t?.teamTricode ?? ""),
    name: [t?.teamCity, t?.teamName].filter(Boolean).join(" "),
    score: Number(t?.score ?? 0),
    wins: t?.wins ?? null,
    losses: t?.losses ?? null,
  };
}

export function normalizeScoreboard(raw: any): { gameDate: string; games: Game[] } {
  const sb = raw?.scoreboard;
  if (!sb || !Array.isArray(sb.games)) {
    throw new Error("unexpected response: no scoreboard.games");
  }
  return {
    gameDate: String(sb.gameDate ?? ""),
    games: sb.games.map(
      (g: any): Game => ({
        gameId: String(g.gameId),
        status: g.gameStatus,
        statusText: String(g.gameStatusText ?? "").trim(),
        period: Number(g.period ?? 0),
        clockSeconds: parseClock(g.gameClock),
        startTimeUTC: String(g.gameTimeUTC ?? ""),
        home: normalizeTeam(g.homeTeam),
        away: normalizeTeam(g.awayTeam),
      }),
    ),
  };
}

const ESPN_STATUS: Record<string, Game["status"]> = { pre: 1, in: 2, post: 3 };

/** '22-9' -> [22, 9]; anything else -> [null, null] */
function parseRecord(summary: unknown): [number | null, number | null] {
  const m = typeof summary === "string" ? /^(\d+)-(\d+)$/.exec(summary) : null;
  return m ? [Number(m[1]), Number(m[2])] : [null, null];
}

function normalizeEspnTeam(c: any): Team {
  const tricode = nbaTricodeFromEspn(String(c?.team?.abbreviation ?? ""));
  const overall = (c?.records ?? []).find((r: any) => r?.type === "total") ?? c?.records?.[0];
  const [wins, losses] = parseRecord(overall?.summary);
  return {
    teamId: NBA_TEAM_IDS[tricode] ?? Number(c?.team?.id),
    tricode,
    name: [c?.team?.location, c?.team?.name].filter(Boolean).join(" "),
    score: Number(c?.score ?? 0),
    wins,
    losses,
  };
}

export function normalizeEspn(raw: any): { gameDate: string; games: Game[] } {
  if (!Array.isArray(raw?.events)) {
    throw new Error("unexpected response: no events");
  }
  return {
    gameDate: String(raw?.day?.date ?? ""),
    games: raw.events.map((e: any): Game => {
      const competitors = e?.competitions?.[0]?.competitors ?? [];
      const home = competitors.find((c: any) => c?.homeAway === "home");
      const away = competitors.find((c: any) => c?.homeAway === "away");
      const state = String(e?.status?.type?.state ?? "");
      const status = ESPN_STATUS[state] ?? 1;
      const start = new Date(e?.date ?? "");
      return {
        gameId: String(e?.id),
        status,
        statusText: String(e?.status?.type?.shortDetail ?? "").trim(),
        period: Number(e?.status?.period ?? 0),
        // ESPN keeps a clock on scheduled and finished games too; match the NBA feeds.
        clockSeconds: status === 2 && typeof e?.status?.clock === "number" ? e.status.clock : null,
        startTimeUTC: Number.isNaN(start.getTime()) ? "" : start.toISOString().replace(".000Z", "Z"),
        home: normalizeEspnTeam(home),
        away: normalizeEspnTeam(away),
      };
    }),
  };
}
/* eslint-enable @typescript-eslint/no-explicit-any */

const SOURCE_CONFIG: Record<
  SourceName,
  { headers: Record<string, string>; normalize: (raw: unknown) => { gameDate: string; games: Game[] } }
> = {
  cdn: { headers: NBA_HEADERS, normalize: normalizeScoreboard },
  espn: { headers: ESPN_HEADERS, normalize: normalizeEspn },
  stats: { headers: NBA_HEADERS, normalize: normalizeScoreboard },
};

type Fetcher = typeof fetch;

/**
 * Try each source in order and return the first that works. Every attempt is
 * recorded, so callers can see which sources are reachable from where the code runs.
 * With `probeAll`, every source is tried even after one succeeds.
 */
export async function getScoreboard(
  opts: { sources?: SourceName[]; probeAll?: boolean; fetcher?: Fetcher; now?: Date } = {},
): Promise<ScoreboardResult> {
  const { sources = DEFAULT_SOURCES, probeAll = false, fetcher = fetch, now } = opts;
  const date = nbaToday(now);
  const attempts: Attempt[] = [];
  let result: ScoreboardResult = { source: null, gameDate: null, games: [], attempts };

  for (const source of sources) {
    if (result.source && !probeAll) break;
    const started = Date.now();
    let httpStatus: number | null = null;
    try {
      const { headers, normalize } = SOURCE_CONFIG[source];
      const res = await fetcher(sourceUrl(source, date), {
        headers,
        signal: AbortSignal.timeout(TIMEOUT_MS),
        cache: "no-store",
      });
      httpStatus = res.status;
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      const parsed = normalize(await res.json());
      attempts.push({ source, ok: true, httpStatus, ms: Date.now() - started });
      if (!result.source) {
        // ESPN leaves out `day` when a date is requested; fall back to the date we asked for.
        result = { source, games: parsed.games, gameDate: parsed.gameDate || date, attempts };
      }
    } catch (e) {
      const error = e instanceof Error ? `${e.name}: ${e.message}` : String(e);
      attempts.push({ source, ok: false, httpStatus, ms: Date.now() - started, error });
    }
  }
  return result;
}
