export default function Home() {
  return (
    <main style={{ maxWidth: 640, margin: "4rem auto", padding: "0 1.5rem", lineHeight: 1.6 }}>
      <h1>NBA Win Probability</h1>
      <p>Live, calibrated win probabilities for NBA games. The dashboard is coming in Week 4.</p>
      <p>
        For now: <a href="/api/scoreboard">today&apos;s scoreboard (JSON)</a> ·{" "}
        <a href="/api/scoreboard?probe=1">source check</a>
      </p>
    </main>
  );
}
