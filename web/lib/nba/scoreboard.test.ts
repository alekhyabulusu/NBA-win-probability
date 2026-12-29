import { describe, expect, it } from "vitest";

import {
  getScoreboard,
  nbaToday,
  normalizeEspn,
  normalizeScoreboard,
  parseClock,
  sourceUrl,
} from "./scoreboard";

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

const ESPN_RAW = {
  day: { date: "2026-12-27" },
  events: [
    {
      id: "401910196",
      date: "2026-12-27T23:00Z",
      status: { clock: 220, period: 2,
        type: { state: "in", shortDetail: "3:40 - 2nd" } },
      competitions: [{ competitors: [
        { homeAway: "home", score: "42", team: { id: "5", abbreviation: "CLE",
          location: "Cleveland", name: "Cavaliers" },
          records: [{ type: "total", summary: "14-17" }, { type: "home", summary: "9-8" }] },
        { homeAway: "away", score: "46", team: { id: "27", abbreviation: "WSH",
          location: "Washington", name: "Wizards" },
          records: [{ type: "total", summary: "12-20" }] },
      ] }],
    },
    {
      id: "401910195",
      date: "2026-12-27T20:30Z",
      status: { clock: 0, period: 4, type: { state: "post", shortDetail: "Final" } },
      competitions: [{ competitors: [
        { homeAway: "away", score: "119", team: { id: "25", abbreviation: "OKC",
          location: "Oklahoma City", name: "Thunder" } },
        { homeAway: "home", score: "102", team: { id: "10", abbreviation: "HOU",
          location: "Houston", name: "Rockets" } },
      ] }],
    },
  ],
};

describe("normalizeEspn", () => {
  it("maps ESPN games to the same shape as the NBA feeds", () => {
    const { gameDate, games } = normalizeEspn(ESPN_RAW);
    expect(gameDate).toBe("2026-12-27");
    expect(games[0]).toEqual({
      gameId: "401910196", status: 2, statusText: "3:40 - 2nd", period: 2, clockSeconds: 220,
      startTimeUTC: "2026-12-27T23:00:00Z",
      home: { teamId: 1610612739, tricode: "CLE", name: "Cleveland Cavaliers", score: 42,
        wins: 14, losses: 17 },
      away: { teamId: 1610612764, tricode: "WAS", name: "Washington Wizards", score: 46,
        wins: 12, losses: 20 },
    });
  });
  it("finds home and away regardless of order, and drops the clock on finished games", () => {
    const final = normalizeEspn(ESPN_RAW).games[1];
    expect([final.home.tricode, final.away.tricode]).toEqual(["HOU", "OKC"]);
    expect([final.status, final.clockSeconds]).toEqual([3, null]);
    expect([final.home.wins, final.home.losses]).toEqual([null, null]);
  });
  it("rejects responses without events", () => {
    expect(() => normalizeEspn({ scoreboard: {} })).toThrow(/no events/);
  });
});

describe("getScoreboard", () => {
  const now = new Date("2026-12-27T21:00:00Z");

  it("uses ESPN when the NBA blocks the request, as in production", async () => {
    const r = await getScoreboard({
      now,
      fetcher: fakeFetch({ "cdn.nba.com": json({ error: "denied" }, 403), "espn.com": json(ESPN_RAW) }),
    });
    expect(r.source).toBe("espn");
    expect(r.games.map((g) => g.home.tricode)).toEqual(["CLE", "HOU"]);
    // stats.nba.com is never tried, so a blocked request doesn't wait for its timeout
    expect(r.attempts.map((a) => [a.source, a.ok, a.httpStatus])).toEqual([
      ["cdn", false, 403],
      ["espn", true, 200],
    ]);
  });

  it("falls back to stats when both cdn and ESPN fail", async () => {
    const r = await getScoreboard({
      now,
      fetcher: fakeFetch({ "cdn.nba.com": json({}, 403), "espn.com": json({}, 500), "stats.nba.com": json(RAW) }),
    });
    expect(r.source).toBe("stats");
    expect(r.attempts.map((a) => a.ok)).toEqual([false, false, true]);
  });

  it("stops at the first working source unless probing", async () => {
    const fetcher = fakeFetch({ "cdn.nba.com": json(RAW), "espn.com": json(ESPN_RAW), "stats.nba.com": json(RAW) });
    expect((await getScoreboard({ now, fetcher })).attempts).toHaveLength(1);
    const probed = await getScoreboard({ now, fetcher, probeAll: true });
    expect(probed.source).toBe("cdn");
    expect(probed.attempts.map((a) => [a.source, a.ok])).toEqual([
      ["cdn", true], ["espn", true], ["stats", true],
    ]);
  });

  it("can be limited to one source", async () => {
    const fetcher = fakeFetch({ "espn.com": json(ESPN_RAW) });
    const r = await getScoreboard({ now, fetcher, sources: ["espn"] });
    expect(r.attempts.map((a) => a.source)).toEqual(["espn"]);
  });

  it("fills gameDate with the requested date when ESPN leaves out `day`", async () => {
    // ESPN only includes `day` when no date is requested, and we always request one.
    const { day: _day, ...withoutDay } = ESPN_RAW; // eslint-disable-line @typescript-eslint/no-unused-vars
    const r = await getScoreboard({ now, fetcher: fakeFetch({ "espn.com": json(withoutDay) }),
      sources: ["espn"] });
    expect(r.gameDate).toBe("2026-12-27");
  });

  it("reports network errors and bad bodies when nothing works", async () => {
    const r = await getScoreboard({ now, fetcher: fakeFetch({ "cdn.nba.com": json({ nope: 1 }) }) });
    expect(r.source).toBeNull();
    expect(r.games).toEqual([]);
    expect(r.attempts[0].error).toMatch(/scoreboard.games/);
    expect(r.attempts[1].error).toMatch(/fetch failed/);
  });

  it("asks each source for the Eastern date", () => {
    expect(sourceUrl("stats", "2026-12-27")).toContain("GameDate=2026-12-27");
    expect(sourceUrl("espn", "2026-12-27")).toContain("dates=20261227");
  });
});
