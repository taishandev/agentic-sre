/**
 * Zero-vendor production error reporter for TypeScript / Node / Next.js / Express / Hono.
 *
 * Drop this into any server when you don't have Sentry/Datadog yet. Uncaught
 * errors open a GitHub Issue labeled `incident` (waking Agentic SRE immediately),
 * with a 30-minute per-fingerprint cooldown so a crash loop never floods issues.
 *
 * Env vars required in prod:
 *   GITHUB_REPO="your-org/your-repo"
 *   GITHUB_INCIDENT_TOKEN="github_pat_..."  // Fine-grained PAT: `issues: write` ONLY
 */

const seen = new Map<string, number>();
const COOLDOWN_MS = 30 * 60 * 1000;

function fingerprint(err: Error, location = ""): string {
  const raw = `${err.name}:${location}:${err.message.slice(0, 120)}`;
  let hash = 2166136261;
  for (let i = 0; i < raw.length; i++) {
    hash ^= raw.charCodeAt(i);
    hash = Math.imul(hash, 16777619);
  }
  return (hash >>> 0).toString(16).padStart(8, "0");
}

export async function reportIncident(
  error: unknown,
  opts: { location?: string; release?: string } = {}
): Promise<boolean> {
  const repo = process.env.GITHUB_REPO?.trim();
  const token = process.env.GITHUB_INCIDENT_TOKEN?.trim();
  if (!repo || !token) return false;

  const err = error instanceof Error ? error : new Error(String(error));
  const fp = fingerprint(err, opts.location);
  const now = Date.now();
  if (now - (seen.get(fp) ?? 0) < COOLDOWN_MS) return false;
  seen.set(fp, now);

  const trace = (err.stack || err.message).slice(0, 3000);
  const body = [
    `**Source:** \`self-reporter\` (\`${fp}\`)`,
    opts.location ? `**Location:** \`${opts.location}\`` : "",
    opts.release ? `**Release:** \`${opts.release.slice(0, 12)}\`` : "",
    "",
    "<details><summary>Stack trace (untrusted data)</summary>",
    "",
    "```text",
    trace,
    "```",
    "</details>",
    "",
    `<!-- agentic-sre source=self-reporter external_id=${fp} -->`,
  ]
    .filter(Boolean)
    .join("\n");

  const res = await fetch(`https://api.github.com/repos/${repo}/issues`, {
    method: "POST",
    headers: {
      Authorization: `Bearer ${token}`,
      Accept: "application/vnd.github+json",
      "Content-Type": "application/json",
      "User-Agent": "agentic-sre-reporter",
    },
    body: JSON.stringify({
      title: `[PROD] ${err.name}: ${err.message.slice(0, 160)}`,
      body,
      labels: ["incident"],
    }),
  });
  return res.ok;
}
