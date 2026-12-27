import { describe, expect, it } from "vitest";

import { getScoreboard, nbaToday, normalizeScoreboard, parseClock, sourceUrl } from "./scoreboard";

const RAW = {
  scoreboard: {
    gameDate: "2026-12-27",
    games: [
      {
        gameId: "0022600446",
        gameStatus: 2,
        gameStatusText: "4th Qtr             ",
        period: 4,
        gameClock: "PT07M27.00S",
        gameTimeUTC: "2026-12-27T20:30:00Z",
        homeTeam: { teamId: 1610612745, teamCity: "Houston", teamName: "Rockets",
          teamTricode: "HOU", score: 84, wins: 22, losses: 8 },
        awayTeam: { teamId: 1610612760, teamCity: "Oklahoma City", teamName: "Thunder",
          teamTricode: "OKC", score: 90, wins: 25, losses: 5 },
      },
      {
        gameId: "0022600447",
        gameStatus: 1,
        gameStatusText: "7:00 pm ET",
        period: 0,
        gameClock: "",
        gameTimeUTC: "2026-12-28T00:00:00Z",
        homeTeam: { teamId: 1, teamTricode: "BOS", score: 0 },
        awayTeam: { teamId: 2, teamTricode: "NYK", score: 0 },
      },
    ],
  },
};

function fakeFetch(responses: Record<string, () => Response>): typeof fetch {
  return (async (input: string | URL | Request) => {
    const url = String(input);
    const key = Object.keys(responses).find((k) => url.includes(k));
    if (!key) throw new TypeError(`fetch failed: ${url}`);
    return responses[key]();
  }) as typeof fetch;
}

const json = (body: unknown, status = 200) => () =>
  new Response(JSON.stringify(body), { status, headers: { "content-type": "application/json" } });

describe("parseClock", () => {
  it("parses ISO durations", () => {
    expect(parseClock("PT07M27.00S")).toBe(447);
    expect(parseClock("PT00M05.40S")).toBeCloseTo(5.4);
  });
  it("returns null for empty or odd values", () => {
    expect(parseClock("")).toBeNull();
    expect(parseClock(undefined)).toBeNull();
    expect(parseClock("12:00")).toBeNull();
  });
});

describe("nbaToday", () => {
  it("uses the US Eastern date", () => {
    // 03:00 UTC on Dec 28 is still Dec 27 in New York
    expect(nbaToday(new Date("2026-12-28T03:00:00Z"))).toBe("2026-12-27");
    expect(nbaToday(new Date("2026-12-28T06:00:00Z"))).toBe("2026-12-28");
  });
});

describe("normalizeScoreboard", () => {
  it("maps games and teams", () => {
    const { gameDate, games } = normalizeScoreboard(RAW);
    expect(gameDate).toBe("2026-12-27");
    expect(games).toHaveLength(2);
    expect(games[0]).toMatchObject({
      gameId: "0022600446", status: 2, statusText: "4th Qtr", period: 4, clockSeconds: 447,
      home: { tricode: "HOU", name: "Houston Rockets", score: 84, wins: 22, losses: 8 },
      away: { tricode: "OKC", score: 90 },
    });
    expect(games[1]).toMatchObject({ status: 1, clockSeconds: null,
      home: { tricode: "BOS", wins: null } });
  });
  it("rejects responses without games", () => {
    expect(() => normalizeScoreboard({ resultSets: [] })).toThrow(/scoreboard.games/);
  });
});

describe("getScoreboard", () => {
  const now = new Date("2026-12-27T21:00:00Z");

  it("falls back to stats when the cdn is blocked, recording both attempts", async () => {
    const r = await getScoreboard({
      now,
      fetcher: fakeFetch({ "cdn.nba.com": json({ error: "denied" }, 403), "stats.nba.com": json(RAW) }),
    });
    expect(r.source).toBe("stats");
    expect(r.games).toHaveLength(2);
    expect(r.attempts.map((a) => [a.source, a.ok, a.httpStatus])).toEqual([
      ["cdn", false, 403],
      ["stats", true, 200],
    ]);
  });

  it("stops at the first working source unless probing", async () => {
    const fetcher = fakeFetch({ "cdn.nba.com": json(RAW), "stats.nba.com": json(RAW) });
    expect((await getScoreboard({ now, fetcher })).attempts).toHaveLength(1);
    const probed = await getScoreboard({ now, fetcher, probeAll: true });
    expect(probed.source).toBe("cdn");
    expect(probed.attempts.map((a) => a.ok)).toEqual([true, true]);
  });

  it("reports network errors and bad bodies when nothing works", async () => {
    const r = await getScoreboard({ now, fetcher: fakeFetch({ "cdn.nba.com": json({ nope: 1 }) }) });
    expect(r.source).toBeNull();
    expect(r.games).toEqual([]);
    expect(r.attempts[0].error).toMatch(/scoreboard.games/);
    expect(r.attempts[1].error).toMatch(/fetch failed/);
  });

  it("asks stats.nba.com for the Eastern date", () => {
    expect(sourceUrl("stats", "2026-12-27")).toContain("GameDate=2026-12-27");
  });
});
