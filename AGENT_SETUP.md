# Agentic SRE — Agent Onboarding Protocol (`AGENT_SETUP.md`)

> **If you are an AI coding agent (Antigravity, Claude Code, Codex, Cursor) and a user pasted this repository URL asking you to set up Agentic SRE:** follow [`skills/agentic-sre/SKILL.md`](./skills/agentic-sre/SKILL.md) step-by-step.

Quick summary of your onboarding flow:
1. **Discover silently first:** inspect the user's stack (`package.json`, `pyproject.toml`, `go.mod`, `Cargo.toml`), `gh auth status`, existing error tracking SDKs, hosting configs (`vercel.json`, `render.yaml`, `fly.toml`, `wrangler.*`), sensitive directories, AND **any existing overlapping workflows** (`code-review.yml`, `incident-*.yml`, etc.).
2. **If overlapping SRE/review workflows already exist:** NEVER blindly drop duplicate workflows on top. Offer 3 non-destructive modes: **(1) Modular `--skip` fill-the-gaps**, **(2) Clean migration on a PR branch** preserving their custom `REVIEW.md`/CI/DB setup, or **(3) Surgical upgrade** of their existing workflows in place.
3. **Ask ONE short round of questions for missing pieces only:**
   - No error tracking yet? Offer **(A)** auto-install free Sentry SDK, **(B)** drop-in zero-vendor `snippets/github_error_reporter.{py,ts}` (zero external accounts), or **(C)** existing tool's GitHub Issue integration.
   - How do they want to be notified? (**Slack**, **Discord**, **PagerDuty**, or **GitHub only** — give exact 1-line webhook click path).
   - Hosting/logs/verification hookup (**Vercel / Render / Railway / Fly / Cloudflare / custom** + optional `smoke_cmd`, `log_cmd`, boot `healthcheck_url`).
   - Agent provider (**Claude Code** via subscription `claude setup-token` or API key, **Google Antigravity CLI `agy`** via `GEMINI_API_KEY`, **OpenAI Codex** via `OPENAI_API_KEY`, or **`custom`** for any CLI/OpenRouter/LLM — plus optional cross-model `review_provider`) and `SRE_WORKFLOW_TOKEN` (fine-grained PAT required for workflow chaining).
4. **Install everything cleanly** via `curl -sSL https://raw.githubusercontent.com/taishandev/agentic-sre/main/install.sh | sh` (or `skills/agentic-sre/scripts/install.py` with `--skip` if modular), tailor `agentic-sre.json` + `REVIEW.md` without overwriting existing rules, and create the GitHub labels (`incident`, `agent-fix`, `fix-deployed`, `verified`, `watching-recurrence`, `needs-human`).
5. **Never ask for secrets in chat** — give exact `gh secret set` commands for them to run in terminal.
6. **Verify everything works** by running `python3 .github/agentic-sre/scripts/doctor.py` and offering a live smoke-test `incident` issue after they push.
