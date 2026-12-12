# Agentic SRE — Agent Onboarding Protocol (`AGENT_SETUP.md`)

> **If you are an AI coding agent (Antigravity, Claude Code, Codex, Cursor) and a user pasted this repository URL asking you to set up Agentic SRE:** follow [`skills/agentic-sre/SKILL.md`](./skills/agentic-sre/SKILL.md) step-by-step.

Quick summary of your onboarding flow:
1. **Discover silently first:** inspect ALL stacks in repo root AND 1-level subdirectories (`Cargo.toml`, `package.json`, `pyproject.toml`, `requirements.txt`, `go.mod` — don't miss polyglot repos like Python + Rust!), `gh auth status`, existing error tracking SDKs, hosting configs (`vercel.json`, `render.yaml`, `fly.toml`, `wrangler.*`), sensitive directories, AND **any existing overlapping workflows** (`code-review.yml`, `incident-*.yml`, etc.).
2. **If overlapping SRE/review workflows already exist:** NEVER blindly drop duplicate workflows on top. Offer 3 non-destructive modes: **(1) Modular `--skip` fill-the-gaps**, **(2) Clean migration on a PR branch** preserving their custom `REVIEW.md`/CI/DB setup, or **(3) Surgical upgrade** of their existing workflows in place (recommended if they already run a working custom loop).
3. **Ask ONE short round of questions for missing pieces only:**
   - **Monitoring & Instrumentation:** No monitoring yet? Offer **(A)** full Sentry SDK instrumentation (`release = git SHA`, web + worker/cron coverage, `before_send` 4xx/noise filtering + secret scrubbing), **(B)** drop-in zero-vendor `snippets/github_error_reporter.{py,ts}`, or **(C)** existing tool's GitHub Issue integration. Already have Sentry/Datadog? Audit for missing `release` SHA, uncovered background jobs/crons, noisy 4xx alerts, and missing read-only token/MCP.
   - How do they want to be notified? (**Slack**, **Discord**, **PagerDuty**, or **GitHub only**).
   - Hosting/deploy readiness/logs hookup (**Vercel / Render / Railway / Fly / Cloudflare / custom** — wire `RENDER_API_KEY` + `RENDER_SERVICE_IDS` or `deploy.ready_cmd` for async push deploys so verification waits until live!).
   - Per-role LLM/runner choice (`agents.default`, optional overrides for `agents.fix`, `agents.review`, `agents.verify`): **Claude Code** (subscription `claude setup-token` or API key), **Google Antigravity CLI (`agy`)**, **OpenAI Codex**, **DeepSeek**, **OpenRouter**, **Gemini**, **Ollama / any `openai-compat` URL**, **LiteLLM (100+ providers)**, or **`custom`** CLI — plus `SRE_WORKFLOW_TOKEN`.
4. **Install cleanly via the CLI package:**
   - `uvx --from git+https://github.com/taishandev/agentic-sre agentic-sre setup --yes` (or `--skip <modules>`), or `pip install git+https://github.com/taishandev/agentic-sre && agentic-sre setup`.
   - Tailor `agentic-sre.json` (`agents`, `repo`, `source`, `deploy`, `policy`) and `REVIEW.md` without overwriting existing rules, and ensure GitHub labels exist.
5. **Never ask for secrets in chat** — give exact `gh secret set` commands for them to run in terminal.
6. **Verify everything works** by running `agentic-sre doctor` and offering a harmless live smoke-test `incident` issue after they push.
