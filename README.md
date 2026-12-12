# Agentic SRE

Drop an autonomous, **100% GitHub-native** SRE loop into any repo in minutes. Works with **any language**, **any alert tool** (or none at all), and **any hosting provider**.

![Agentic SRE](./assets/agentic-sre-diagram.jpg)

## Setup (Literally Just Paste This Link Into Your Agent)

Open **Antigravity**, **Claude Code**, **Codex**, or **Cursor** inside your repo and type:

```text
Set up https://github.com/taishandev/agentic-sre in this repo
```

Your agent reads [`AGENT_SETUP.md`](./AGENT_SETUP.md) / [`SKILL.md`](./skills/agentic-sre/SKILL.md) and handles onboarding interactively for **both greenfield repos and teams that already have partial SRE/review setups**:
1. **Auto-detects your repo** — stack (`Node`, `Python`, `Go`, `Rust`), lint/test commands, deploy host, alert SDKs, sensitive paths (`auth/`, `billing/`, `migrations/`), AND any existing overlapping workflows (`code-review.yml`, `incident-*.yml`) so it never double-fires or breaks your current setup.
2. **Plug-and-play or modular** — starting from scratch? Installs the full loop. Already have a working review or alert workflow? Offers modular `--skip`, clean PR migration, or surgical upgrades in place.
3. **No Sentry or Datadog yet?** Either installs free Sentry for your stack OR drops in our 40-line **zero-vendor GitHub Error Reporter** (`snippets/`) — zero external accounts needed.
4. **Runs `doctor.py`** to verify workflows, Claude GitHub App, secrets, and a live Slack/Discord test ping before you push.

*(Prefer installing as a reusable Agent Skill? `npx skills add taishandev/agentic-sre` — or plain CLI: `curl -sSL https://raw.githubusercontent.com/taishandev/agentic-sre/main/install.sh | sh`)*

---

## How it works

1. **Prod Issue** — An alert opens a GitHub Issue labeled `incident` (via Sentry, Datadog, PostHog, BetterStack, Grafana, CloudWatch, our built-in zero-vendor error reporter, or a 10-min GitHub Actions poller).
2. **Fix Agent** — Wakes in GitHub Actions with recent `git log`, optional Render/Vercel/custom runtime logs (`fetch_logs.py`), alert context, and read-only MCPs. Writes a failing regression test, runs your test suite, and **opens a GitHub PR** — or escalates straight to **Slack / Discord / PagerDuty** if it's a vendor outage, missing secret, or infra issue.
3. **Review Agent (Fresh Context)** — Runs on every PR in a clean CI job with zero shared memory. Independently derives the root cause, checks for symptom-hiding (`try/except`), runs deterministic guardrails, and writes a strict JSON verdict (`pass` / `comments` / `block`). If blocked, loops back to Fix Agent automatically.
4. **Verification Agent (4-Layer Honest Verification)** — Runs after you merge and deploy (Vercel, Render, Railway, Fly, Cloudflare, AWS, or GitHub Actions) at **\$0 LLM cost** unless something fails:
   - **Frequent bugs / smoke tests:** watches exact error recurrence + post-deploy runtime logs (`log_cmd`, checking BOTH the original bug and new collateral 5xx spikes!) + optional `smoke_cmd`. Clean -> **`✅ Verified`** + auto-closes issue.
   - **Rare / scheduled bugs (e.g. runs every Thursday):** checks deploy boot + runtime logs, never fakes `✅ Verified`, and **auto-closes under `watching-recurrence`** ("fixed unless it comes back") — automatically reopening & retrying Fix Agent if it ever recurs.
   - **Failure / regression:** wakes Verification Agent to diagnose why and loops back to Fix Agent (or pages a human).

---

## Why this won't wreck prod

- **100% GitHub-native.** GitHub Issues + labels (`incident`, `agent-fix`, `attempt-1`, `fix-deployed`, `needs-human`) are the entire state machine. Zero extra servers, zero database.
- **Human merges by default** (`auto_merge: false`). Agents open & independently review PRs; you merge.
- **Runs on your Claude subscription** (`CLAUDE_CODE_OAUTH_TOKEN` via `claude setup-token`) or `ANTHROPIC_API_KEY`.
- **Prompt-injection hardened.** Alert payloads and stack traces are untrusted data; `.github/` and protected paths are locked in CI; Discord/Slack notifiers strip `@everyone` / `<!channel>` injection.
- **No premature auto-close.** Deterministic CI guardrails block `Fixes #123` / `Resolves PROJ-42` so incidents never close on merge before prod verification proves the fix held.
- **Anti-storm & turn caps.** Caps attempts per incident, caps incidents/hour (so 1 DB outage doesn't fire 20 agents), and enforces a ~25-turn escape hatch.

---

## Prerequisites & GitHub Secrets

1. Install the **Claude GitHub App** on your repo: https://github.com/apps/claude *(required for Fix Agent PRs to trigger `sre-review.yml`)*.
2. Set your repo secrets (`gh secret set` or Settings -> Secrets -> Actions):

| Secret | Required? | What it powers |
| :--- | :--- | :--- |
| `CLAUDE_CODE_OAUTH_TOKEN` *(or `ANTHROPIC_API_KEY`)* | **Yes** | Runs Fix / Review / Verify agents (`claude setup-token` uses your Claude subscription) |
| `SRE_WORKFLOW_TOKEN` | **Yes** *(for polling & auto-loops)* | Fine-grained PAT (`actions: write`, `issues: write`, `pull_requests: write`) — GitHub blocks default `GITHUB_TOKEN` from chaining workflows |
| `SLACK_WEBHOOK_URL` / `DISCORD_WEBHOOK_URL` / `PAGERDUTY_ROUTING_KEY` | Optional (any/all) | Mirrors incident updates and pages humans on `needs-human` |
| `SENTRY_READ_TOKEN` *(or `DD_API_KEY` + `DD_APP_KEY`)* | Optional | Read-only alert polling + Sentry MCP + post-deploy recurrence check |
| `RENDER_API_KEY` + `RENDER_SERVICE_ID` *(or `VERCEL_TOKEN` + `VERCEL_PROJECT_ID`)* | Optional | Read-only deploy & runtime log context for Fix Agent |

---

## Preflight Check & Tests

```bash
# Verify your setup, secrets, and healthcheck
python3 .github/agentic-sre/scripts/doctor.py

# Run the repo's unit test suite
python3 -m unittest discover -s tests -v
```

MIT Licensed — built by [@taishandev](https://x.com/taishandev).
