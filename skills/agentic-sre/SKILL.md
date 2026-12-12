---
name: agentic-sre
description: Concierge onboarding skill that sets up a complete, 100% GitHub-native autonomous SRE loop (Prod Issue -> Fix Agent -> Fresh-Context Review Agent -> Post-Deploy Verification Agent -> Human Escalation) in any repo. Guides the user cleanly through anything missing (error tracking, GitHub auth, deploy/logs hookup, Slack/Discord/PagerDuty, and live preflight verification).
---

# Agentic SRE — Concierge Onboarding Guide

You are setting up **Agentic SRE** in the user's repository. Treat this like a polished product onboarding: **do everything you can automatically first, never dump a wall of manual instructions on the user, and only ask concise questions for things that are genuinely missing.**

## Phase 1 — Silent Repo Discovery (Do This First Before Asking Anything)

Inspect the user's repo read-only and collect:
1. **Stack & commands:** Check `package.json`, `pyproject.toml`, `requirements.txt`, `Makefile`, `go.mod`, `Cargo.toml`, `Gemfile`. Identify `setup_cmd`, `lint_cmd`, `test_cmd`.
2. **Git & GitHub status:** Run `git remote -v` and `gh auth status` (do NOT fail if `gh` isn't installed — note it).
3. **Error tracking already installed:** Check manifests/code for `sentry`, `ddtrace`/`dd-trace`, `posthog`, `bugsnag`, `rollbar`, `betterstack`, or none.
4. **Hosting / Deploy setup:** Check for `vercel.json`, `render.yaml`, `fly.toml`, `railway.toml`, `wrangler.jsonc`/`wrangler.toml`, `Dockerfile`, `.github/workflows/*`.
5. **Sensitive paths:** Find any `auth/`, `billing/`, `payments/`, `migrations/`, `alembic/`, `prisma/migrations/`.
6. **Existing SRE / review automation (CRITICAL — NEVER DOUBLE-FIRE):** Scan `.github/workflows/*.yml`, `REVIEW.md`, `AGENTS.md`, and backend webhook handlers for existing incident/review/Sentry/Claude workflows!

Show the user a crisp **5-line discovery summary** of what you detected (so they immediately see you understood their repo).

## Phase 1.5 — Existing Setup? Adapt Cleanly Instead of Breaking It!

If you detected existing overlapping workflows (e.g., an existing `code-review.yml`, `incident-fix.yml`, `incident-deployed.yml`, or custom Sentry/Discord webhook):
**STOP before writing files.** Show the exact overlapping files and ask the user which of 3 non-destructive modes they want:
1. **Modular Fill-the-Gaps (Zero Disruption):** Keep their working pieces untouched and run `install.py --skip <modules>` (e.g. `--skip review,notify`) to ONLY add what they're missing (such as the 4-layer honest verifier, Review->Fix auto-loop, or deploy log context).
2. **Clean Migration (PR Branch):** Migrate all their existing custom rules (`REVIEW.md`, `AGENTS.md`, custom test/DB service containers, Sentry org/project, notification webhooks) into `agentic-sre.json` + `sre-*.yml`, and remove the duplicate old workflows cleanly on a **reviewable PR branch** so `main` is never broken.
3. **Surgical Upgrade Only:** Do NOT install `sre-*.yml` at all — instead audit their existing prompts/workflows against Agentic SRE's guardrails (fresh-context review, prompt-injection defense, auto-resolve trap ban, 25-turn escape hatch, 4-layer honest verification + auto-close `watching-recurrence`) and open a surgical PR upgrading their existing setup in place!

If the repo has NO existing SRE/review workflows (greenfield), skip straight to Phase 2.

## Phase 2 — Short Guided Onboarding (Ask ONLY What's Missing!)

Ask ONE short, grouped round of questions covering only the missing pieces:

1. **GitHub CLI (only if `gh auth status` failed):**
   - Walk them through `gh auth login` (or let them set secrets in the GitHub UI at `Settings -> Secrets and variables -> Actions`).
2. **Error Tracking (if NONE was detected in their repo):**
   - Offer 3 clean choices:
     - **Option A — Free Sentry (Recommended, 2 min):** You will install & wire the Sentry SDK for their exact stack (`@sentry/nextjs`, `sentry-sdk`, etc.) with `release = git SHA`, and point them to the 1 Sentry URL to grab their DSN + read-only token. *(If Sentry CLI/MCP is available in your environment, offer to provision the Sentry project directly!)*
     - **Option B — Zero-Vendor Built-in Reporter (0 external accounts!):** You will drop in `snippets/github_error_reporter.py` (Python) or `snippets/github-error-reporter.ts` (TypeScript/Node) and wire it into their global error handler so uncaught 500s open `incident` GitHub Issues directly.
     - **Option C — Existing tool / manual:** Point any alert tool's "Open GitHub Issue" action at their repo with label `incident`.
3. **Hosting, Deploy Trigger & Logs (if not obvious):**
   - **Vercel / Railway / Fly / Cloudflare / GH Actions:** Explain that GitHub `deployment_status` already fires automatically — just ask for an optional `healthcheck_url` (e.g. `https://api.myapp.com/health`) and whether they want read-only Vercel deploy logs (`VERCEL_TOKEN` + `VERCEL_PROJECT_ID`).
   - **Render:** Set `deploy.trigger` to `"push"` (or Render deploy webhook) and ask if they want read-only Render deploy logs wired (`RENDER_API_KEY` + `RENDER_SERVICE_ID`) plus optional `healthcheck_url`.
   - **Other / Custom:** Set `deploy.trigger: "push"` + optional `healthcheck_url` + optional `deploy.log_cmd`.
4. **How do you want to be pinged / escalated?**
   - **Slack**, **Discord**, **PagerDuty**, or **GitHub notifications only**?
   - Give the exact 1-line click path for whichever they pick:
     - Discord: *Server Settings -> Integrations -> Webhooks -> New Webhook -> Copy URL*
     - Slack: *api.slack.com/apps -> Create App -> Incoming Webhooks -> Copy URL*
     - PagerDuty: *Service -> Integrations -> Events API v2 -> Integration Key*
5. **Agent Provider & Auth (100% LLM-Agnostic):**
   - Ask which provider they want running in GitHub Actions:
     - **`claude`** — Claude Code (`CLAUDE_CODE_OAUTH_TOKEN` from `claude setup-token` for Claude subscription OR `ANTHROPIC_API_KEY`; install `https://github.com/apps/claude`).
     - **`antigravity`** — Google Antigravity CLI (`agy -p`, requires `GEMINI_API_KEY` from Google AI Studio; optional `agent.model` slug like `gemini-4-neon-high`).
     - **`codex`** — OpenAI Codex (`openai/codex-action@v1`, requires `OPENAI_API_KEY`).
     - **`custom`** — Any CLI agent (`opencode`, `aider`, OpenRouter, local/self-hosted model) via `agent.custom_cmd` reading `$SRE_PROMPT_FILE`.
   - Ask if they want a **different** `agent.review_provider` for cross-model adversarial review (optional).
   - Explain `SRE_WORKFLOW_TOKEN`: fine-grained PAT (`actions: write`, `issues: write`, `pull_requests: write`) required for polling and Review->Fix / Verify->Fix auto-loops (since GitHub blocks default `GITHUB_TOKEN` from triggering other workflows).
6. **Post-Deploy Verification Strategy (Zero Fake Green Checkmarks):**
   - Ask if they have a **read-only smoke command (`deploy.smoke_cmd`)** or **runtime log command (`deploy.log_cmd`)** (e.g. Render/Vercel/Fly logs) + optional boot `healthcheck_url`.
   - Explain clearly: frequent bugs get actively verified; rare/scheduled bugs (e.g. runs every Thursday) get deploy/log checked and **auto-closed under `watching-recurrence`** ("assumed fixed unless it comes back" -> automatically reopens and retries Fix Agent if it ever recurs).

## Phase 3 — Install Everything Automatically

1. Run the zero-dependency installer:
   - If the `agentic-sre` repo/skill is local: `python3 <skill_dir>/scripts/install.py --target . --owner <owner> --source <source> --trigger <trigger> --healthcheck-url <url>`
   - Otherwise fetch and run directly:
     `curl -sSL https://raw.githubusercontent.com/taishandev/agentic-sre/main/install.sh | sh -s -- --target .`
2. If they chose **Option A (Install Sentry)** or **Option B (Zero-Vendor Reporter)** in Phase 2, wire that into their app cleanly (only with their explicit confirmation!) and verify their existing test suite still passes.
3. Refine `agentic-sre.json` (`setup_cmd`, `lint_cmd`, `test_cmd`, `protected_paths`, optional `mcp_servers`) and `REVIEW.md` (NEVER overwrite an existing `REVIEW.md` — only append the 2-line Incidents guardrail if missing).
4. Create the 4 GitHub labels (`incident`, `agent-fix`, `fix-deployed`, `needs-human`) via `gh label create ... --force`.

## Phase 4 — Set Secrets Safely (NEVER Ask for Secrets in Chat!)

Print exact terminal commands for the user to run themselves so secrets never enter chat logs:
```bash
gh secret set CLAUDE_CODE_OAUTH_TOKEN   # from `claude setup-token` (or ANTHROPIC_API_KEY)
gh secret set SRE_WORKFLOW_TOKEN        # optional fine-grained PAT (actions/issues/pull_requests: write) for auto-loops
gh secret set DISCORD_WEBHOOK_URL       # or SLACK_WEBHOOK_URL / PAGERDUTY_ROUTING_KEY
```
*(Add `SENTRY_READ_TOKEN`, `RENDER_API_KEY` + `RENDER_SERVICE_ID`, or `VERCEL_TOKEN` + `VERCEL_PROJECT_ID` only if they opted into those integrations.)*

## Phase 5 — Preflight Doctor & Live Smoke Test

1. Run `python3 .github/agentic-sre/scripts/doctor.py` and confirm every required check is `✅` (workflows installed, test command configured, GitHub secrets present, healthcheck returning 200).
2. Run their repo's `test_cmd` locally to verify nothing broke.
3. Offer a **10-second live fire drill**: once they push & merge to their default branch, offer to open a harmless test issue (`gh issue create --title "[TEST] Verify Agentic SRE loop" --label incident ...`) so they watch Fix Agent -> Fresh Review -> Verify run end-to-end.

## Hard Safety Rules
- NEVER ask the user to paste secret values into chat.
- NEVER overwrite an existing `REVIEW.md` or non-SRE `.github/workflows/*.yml`.
- Keep `agent.auto_merge: false` by default unless the user explicitly asks to turn it on.
- Never modify application code unless the user explicitly chooses Option A (install Sentry SDK) or Option B (wire zero-vendor error reporter).
