---
name: agentic-sre
description: Concierge onboarding skill that sets up a complete, 100% GitHub-native, 100% LLM-agnostic autonomous SRE loop (Prod Issue -> Fix Agent -> Fresh-Context Review Agent -> Post-Deploy Verification Agent -> Human Escalation) in any repo. Supports any model/provider per role (Claude Code, Antigravity CLI, Codex, DeepSeek, OpenRouter, Ollama/OpenAI-compat, LiteLLM, Custom CLI) and adapts safely to existing workflows.
---

# Agentic SRE — Concierge Onboarding Guide

You are setting up **Agentic SRE** in the user's repository. Treat this like a polished product onboarding: **do everything you can automatically first, never dump a wall of manual instructions on the user, and only ask concise questions for things that are genuinely missing.**

## Phase 1 — Silent Repo Discovery (Do This First Before Asking Anything)

Inspect the user's repo read-only and collect:
1. **ALL stacks & commands (root AND 1-level subdirs!):** Check `Cargo.toml`, `package.json`, `pyproject.toml`, `requirements.txt`, `Makefile`, `go.mod`, `Gemfile` in root AND subdirectories (e.g. `rust/`, `backend/`, `api/`, `web/`). In polyglot repos, confirm which stack actually runs in production (check `Dockerfile` / `render.yaml` / `fly.toml`).
2. **Git & GitHub status:** Run `git remote -v` and `gh auth status` (do NOT fail if `gh` isn't installed — note it).
3. **Error tracking already installed:** Check manifests/code for `sentry`, `ddtrace`/`dd-trace`, `posthog`, `bugsnag`, `rollbar`, `betterstack`, or none.
4. **Hosting / Deploy setup:** Check for `vercel.json`, `render.yaml`, `fly.toml`, `railway.toml`, `wrangler.jsonc`/`wrangler.toml`, `Dockerfile`, `.github/workflows/*`.
5. **Sensitive paths:** Find any `auth/`, `billing/`, `payments/`, `migrations/`, `alembic/`, `prisma/migrations/`.
6. **Existing SRE / review automation (CRITICAL — NEVER DOUBLE-FIRE):** Scan `.github/workflows/*.yml`, `REVIEW.md`, `AGENTS.md`, and backend webhook handlers for existing incident/review/Sentry/Claude workflows!

Show the user a crisp **5-line discovery summary** of what you detected.

## Phase 1.5 — Existing Setup? Adapt Cleanly Instead of Breaking It!

If you detected existing overlapping workflows (e.g., an existing `code-review.yml`, `incident-fix.yml`, `incident-deployed.yml`, or custom Sentry/Discord webhook):
**STOP before writing files.** Show the exact overlapping files and ask the user which of 3 non-destructive modes they want:
1. **Surgical Upgrade Only (Best if their loop already works):** Do NOT install duplicate `sre-*.yml` files — audit their existing workflows against Agentic SRE's guardrails (deterministic closing-keyword + protected-path check, live-deploy wait, verified-watermark anti-loop, right production language toolchain) and open a surgical PR upgrading their existing setup in place.
2. **Modular Fill-the-Gaps:** Keep their working pieces untouched and run `agentic-sre setup --skip <modules>` (e.g. `--skip review,notify`) to ONLY add missing stages.
3. **Clean Migration (PR Branch):** Migrate all custom rules (`REVIEW.md`, `AGENTS.md`, DB/test containers, Sentry org/project, webhooks) into `agentic-sre.json` + `sre-*.yml`, removing old duplicate workflows cleanly on a PR branch.

If the repo has NO existing SRE/review workflows (greenfield), skip straight to Phase 2.

## Phase 2 — Short Guided Onboarding (Ask ONLY What's Missing!)

Ask ONE short, grouped round of questions covering only the missing pieces:

1. **GitHub CLI (only if `gh auth status` failed):** Walk them through `gh auth login` (or GitHub UI `Settings -> Secrets and variables -> Actions`).
2. **Monitoring & Instrumentation (Greenfield OR Existing Audit):**
   - **If NONE was detected:**
     - **Option A — Full Sentry Instrumentation (Recommended, 2 min):** Install & wire the Sentry SDK for their exact stack (`@sentry/nextjs`, `@sentry/node`, `sentry-sdk[fastapi/django/celery]`, `sentry-go`, `sentry` Rust crate) covering ALL 4 production essentials:
       1. **`release = git SHA` + `environment = production`** (reads `VERCEL_GIT_COMMIT_SHA`, `RENDER_GIT_COMMIT`, `FLY_IMAGE_REF`, `GITHUB_SHA`, or `GIT_SHA`) so Fix & Verification agents know which deploy broke/fixed the error.
       2. **Unhandled errors everywhere (frontend, backend, workers, crons)** — wire error boundaries on frontend, global exception handlers on backend, and wrappers on async tasks/scheduled jobs so silent failures never go unseen.
       3. **Holistic health checks & key latency metrics** — if they only have a dummy `200 OK` `/health` route (or none), offer to wire a real readiness check (DB ping, queue/cache reachability, latency check) that `deploy.smoke_cmd` / `healthcheck_url` can actually verify.
       4. **Noise filtering (`before_send` / `ignore_errors`) + secret scrubbing** — drop expected 4xx / client validation / bot-scanner noise and strip auth headers/tokens so alerts only fire on real broken prod behavior.
       5. **Alert rule + read-only token:** guide them to create 1 alert rule for unresolved/regressed prod errors (and add `SENTRY_READ_TOKEN` for Sentry MCP + polling).
     - **Option B — Zero-Vendor Built-in Reporter (0 external accounts):** Drop in `snippets/github_error_reporter.py` or `snippets/github-error-reporter.ts` into their global error handler + worker wrappers.
     - **Option C — Existing tool / manual:** Point any alert tool's "Open GitHub Issue" action at their repo with label `incident`.
   - **If Sentry / Datadog / monitoring IS already installed:** Audit it silently and flag any of the 4 gaps that starve SRE agents — missing `release` git SHA, uncovered background workers/crons, noisy 4xx alerts without `before_send` filtering, or missing `SENTRY_READ_TOKEN` / MCP context — and offer to patch them cleanly on a PR!
3. **Hosting, Live-Deploy Wait & Logs:**
   - **Vercel / Railway / Fly / Cloudflare / GH Actions:** `deployment_status` already fires after deploy succeeds — ask for optional `smoke_cmd` / `log_cmd` / `healthcheck_url`.
   - **Render / Async Push Deploys:** Set `deploy.trigger: "push"` AND wire `RENDER_API_KEY` + `RENDER_SERVICE_IDS` (or `deploy.ready_cmd`) so `agentic-sre deploy-check` waits until EVERY service is genuinely live on `DEPLOYED_SHA` before verifying!
4. **Notification / Escalation Channel:** **Slack**, **Discord**, **PagerDuty**, or **GitHub only** (give exact 1-line webhook click path).
5. **Per-Role LLM / Agent Runners (100% LLM-Agnostic):**
   - Ask which runner/model they want in `agents.default` (and optionally a DIFFERENT model/provider for `agents.review` or `agents.verify`):
     - **`claude`** — Claude Code (`CLAUDE_CODE_OAUTH_TOKEN` via `claude setup-token` OR `ANTHROPIC_API_KEY`; install `https://github.com/apps/claude`).
     - **`antigravity`** — Google Antigravity CLI (`agy -p`, `GEMINI_API_KEY`).
     - **`codex`** — OpenAI Codex (`openai/codex-action@v1`, `OPENAI_API_KEY`).
     - **`deepseek` / `openrouter` / `gemini` / `openai` / `groq` / `together` / `ollama` / `openai-compat`** — Built-in zero-dep tool-calling agent for ANY OpenAI-compatible API or self-hosted endpoint (`base_url` + `model` + `api_key_env`).
     - **`litellm`** — 100+ providers (Bedrock, Vertex, Azure, Anthropic, Kimi, Qwen, etc.).
     - **`custom`** — Any CLI (`opencode`, `aider`, etc.) via `custom_cmd` reading `$SRE_PROMPT_FILE`.
   - Explain `SRE_WORKFLOW_TOKEN`: fine-grained PAT (`actions: write`, `issues: write`, `pull_requests: write`) required for polling, non-Claude PR reviews, and Review->Fix / Verify->Fix auto-loops.

## Phase 3 — Install Cleanly via the CLI

1. Run the official CLI installer (prefers `uvx`, falls back to `pip`):
   - `uvx --from git+https://github.com/taishandev/agentic-sre agentic-sre setup --target . --yes` *(pass `--skip ...` if modular)*
   - Or: `pip install git+https://github.com/taishandev/agentic-sre && agentic-sre setup --target . --yes`
2. If they chose **Option A (Sentry)** or **Option B (Zero-Vendor Reporter)**, wire it cleanly (only with confirmation) and run their tests.
3. Tailor `agentic-sre.json` (`agents`, `repo`, `source` including optional `alert_prefixes` for Sentry project short IDs so Linear/Jira IDs are never falsely blocked, `deploy`, `policy`) and `REVIEW.md` (NEVER overwrite an existing `REVIEW.md`).
4. Ensure GitHub labels exist (`incident`, `agent-fix`, `fix-deployed`, `verified`, `watching-recurrence`, `needs-human`).

## Phase 4 — Set Secrets Safely (NEVER Ask for Secrets in Chat!)

Print exact `gh secret set` commands for their chosen provider(s) and integrations so secrets never enter chat logs.

## Phase 5 — Preflight Doctor & Live Smoke Test

1. Run `agentic-sre doctor` and confirm every required check is `✅`.
2. Run their repo's `test_cmd` locally to verify nothing broke.
3. Offer a harmless test `incident` issue once they push to their default branch so they can watch Fix -> Fresh Review -> Verify run end-to-end.

## Hard Safety Rules
- NEVER ask the user to paste secret values into chat.
- NEVER overwrite an existing `REVIEW.md` or non-SRE `.github/workflows/*.yml`.
- Keep `policy.auto_merge: false` by default unless the user explicitly asks to enable it.
- Never modify application code unless the user explicitly chooses Option A (Sentry SDK) or Option B (zero-vendor reporter).
