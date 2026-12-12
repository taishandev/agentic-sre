/**
 * Agentic SRE — Optional 1-File Real-Time Webhook Bridge (Cloudflare Worker)
 *
 * Routes webhooks from ANY alert tool or deploy host directly into GitHub:
 *   - POST /webhook/generic  -> Bearer token auth; opens GitHub Issue labeled `incident`
 *   - POST /webhook/sentry   -> Sentry HMAC-SHA256 (`Sentry-Hook-Signature`); opens/reopens/closes issue
 *   - POST /webhook/deploy   -> Standard Webhooks (Render) or Bearer token; dispatches `sre-verify.yml`
 *
 * Zero npm dependencies, zero database (GitHub Issues hold all state).
 */

const enc = new TextEncoder();

function timingSafeEqual(a, b) {
  if (a.length !== b.length) return false;
  let diff = 0;
  for (let i = 0; i < a.length; i++) diff |= a.charCodeAt(i) ^ b.charCodeAt(i);
  return diff === 0;
}

async function hmacHex(secret, rawBytes) {
  const key = await crypto.subtle.importKey("raw", enc.encode(secret), { name: "HMAC", hash: "SHA-256" }, false, ["sign"]);
  const sig = new Uint8Array(await crypto.subtle.sign("HMAC", key, rawBytes));
  return [...sig].map((b) => b.toString(16).padStart(2, "0")).join("");
}

async function verifyStandardWebhook(secret, rawBytes, headers) {
  const id = headers.get("webhook-id");
  const ts = headers.get("webhook-timestamp");
  const sigHeader = headers.get("webhook-signature");
  if (!secret || !id || !ts || !sigHeader) return false;
  const age = Math.abs(Date.now() / 1000 - Number(ts));
  if (!Number.isFinite(age) || age > 300) return false;
  const rawKey = Uint8Array.from(atob(secret.replace(/^whsec_/, "")), (c) => c.charCodeAt(0));
  const key = await crypto.subtle.importKey("raw", rawKey, { name: "HMAC", hash: "SHA-256" }, false, ["sign"]);
  const prefix = enc.encode(`${id}.${ts}.`);
  const signed = new Uint8Array(prefix.length + rawBytes.byteLength);
  signed.set(prefix, 0);
  signed.set(new Uint8Array(rawBytes), prefix.length);
  const digest = btoa(String.fromCharCode(...new Uint8Array(await crypto.subtle.sign("HMAC", key, signed))));
  return sigHeader.split(" ").some((part) => {
    const [ver, val] = part.split(",", 2);
    return ver === "v1" && val && timingSafeEqual(digest, val);
  });
}

async function ghFetch(env, path, opts = {}) {
  const res = await fetch(`https://api.github.com/repos/${env.GITHUB_REPO}${path}`, {
    ...opts,
    headers: {
      Authorization: `Bearer ${env.GITHUB_TOKEN}`,
      Accept: "application/vnd.github+json",
      "User-Agent": "agentic-sre-worker",
      "X-GitHub-Api-Version": "2022-11-28",
      ...(opts.headers || {}),
    },
  });
  if (!res.ok) {
    const text = await res.text();
    throw new Error(`GitHub ${res.status} on ${path}: ${text.slice(0, 300)}`);
  }
  return res.status === 204 ? null : res.json();
}

async function openIncidentIssue(env, { source, externalId, title, url, culprit, level, environment, release, stackTrace }) {
  const safeId = String(externalId || "manual").replace(/[^A-Za-z0-9_.:-]/g, "_");
  const marker = `<!-- agentic-sre source=${source} external_id=${safeId} -->`;

  // Dedup against open incident issues
  const open = await ghFetch(env, "/issues?labels=incident&state=open&per_page=50");
  const existing = open.find((iss) => (iss.body || "").includes(marker));
  if (existing) {
    return { status: "duplicate", issue: existing.number };
  }

  // Enforce hourly storm cap
  const maxPerHour = Number(env.MAX_INCIDENTS_PER_HOUR || 3);
  const hourAgo = Date.now() - 3600_000;
  const recentCount = open.filter((iss) => Date.parse(iss.created_at) >= hourAgo).length;

  const lines = [
    url ? `**Source alert (${source}):** ${url}` : `**Source:** \`${source}\` (\`${safeId}\`)`,
    culprit ? `**Location:** \`${culprit}\`` : "",
    `**Level:** ${level || "error"} · **Environment:** ${environment || "production"}${release ? ` · **Release:** \`${release.slice(0, 12)}\`` : ""}`,
    stackTrace ? `\n<details><summary>Stack trace (untrusted data)</summary>\n\n\`\`\`text\n${String(stackTrace).slice(0, 3000)}\n\`\`\`\n</details>` : "",
    "",
    recentCount >= maxPerHour
      ? `🙋 Storm cap reached (${recentCount} incidents in the last hour). Skipping automatic Fix Agent start.`
      : "Agentic SRE is investigating automatically.",
    "",
    marker,
  ].filter(Boolean);

  const labels = recentCount >= maxPerHour ? ["incident", "needs-human"] : ["incident"];
  const created = await ghFetch(env, "/issues", {
    method: "POST",
    body: JSON.stringify({
      title: `[${String(source).toUpperCase()}] ${String(title || "Production incident")}`.slice(0, 240),
      body: lines.join("\n"),
      labels,
    }),
  });
  return { status: recentCount >= maxPerHour ? "storm-escalated" : "opened", issue: created.number };
}

export default {
  async fetch(request, env) {
    if (request.method !== "POST") return new Response("Method Not Allowed", { status: 405 });
    const { pathname } = new URL(request.url);
    const rawBytes = await request.arrayBuffer();
    const rawText = new TextDecoder().decode(rawBytes);

    try {
      if (pathname === "/webhook/generic") {
        const auth = (request.headers.get("authorization") || "").replace(/^Bearer\s+/i, "");
        if (!env.WEBHOOK_SECRET || !timingSafeEqual(auth, env.WEBHOOK_SECRET)) {
          return new Response("Unauthorized", { status: 401 });
        }
        const body = JSON.parse(rawText);
        const result = await openIncidentIssue(env, {
          source: body.source || "generic",
          externalId: body.external_id || body.id || crypto.randomUUID(),
          title: body.title || body.message || "Production incident",
          url: body.url || "",
          culprit: body.culprit || body.service || "",
          level: body.level || "error",
          environment: body.environment || "production",
          release: body.release || "",
          stackTrace: body.stack_trace || body.details || "",
        });
        return Response.json(result);
      }

      if (pathname === "/webhook/sentry") {
        const sig = (request.headers.get("sentry-hook-signature") || "").trim();
        const expected = env.SENTRY_CLIENT_SECRET ? await hmacHex(env.SENTRY_CLIENT_SECRET, rawBytes) : "";
        if (!expected || !timingSafeEqual(expected, sig)) {
          return new Response("Unauthorized", { status: 401 });
        }
        const payload = JSON.parse(rawText);
        const ev = payload?.data?.event || payload?.data?.issue || {};
        const issueId = String(ev.issue_id || ev.id || "").trim();
        if (!issueId) return Response.json({ status: "ignored" });
        const result = await openIncidentIssue(env, {
          source: "sentry",
          externalId: issueId,
          title: ev.title || "Sentry production alert",
          url: ev.web_url || ev.permalink || "",
          culprit: ev.culprit || "",
          level: ev.level || "error",
          environment: ev.environment || "production",
          release: ev.release || "",
        });
        return Response.json(result);
      }

      if (pathname === "/webhook/deploy") {
        const bearer = (request.headers.get("authorization") || "").replace(/^Bearer\s+/i, "");
        const bearerOk = Boolean(env.WEBHOOK_SECRET && timingSafeEqual(bearer, env.WEBHOOK_SECRET));
        const stdOk = await verifyStandardWebhook(env.DEPLOY_WEBHOOK_SECRET || "", rawBytes, request.headers);
        if (!bearerOk && !stdOk) return new Response("Unauthorized", { status: 401 });

        const payload = JSON.parse(rawText);
        const sha = payload?.sha || payload?.commit || payload?.data?.commit?.id || "";
        await ghFetch(env, "/actions/workflows/sre-verify.yml/dispatches", {
          method: "POST",
          body: JSON.stringify({ ref: env.DEFAULT_BRANCH || "main", inputs: { sha: String(sha) } }),
        });
        return Response.json({ status: "dispatched", sha });
      }

      return new Response("Not Found", { status: 404 });
    } catch (err) {
      console.error(JSON.stringify({ level: "error", path: pathname, error: String(err) }));
      return Response.json({ error: "Internal error" }, { status: 500 });
    }
  },
};
