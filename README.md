# Agentic SRE

Drop an autonomous, **100% GitHub-native, 100% LLM-agnostic** SRE loop into any repo in minutes. Pick **any LLM or coding agent independently per role** (Fix, Fresh Review, Verification) — **Claude Code**, **Google Antigravity CLI**, **OpenAI Codex**, **DeepSeek**, **OpenRouter**, **Gemini**, **Ollama / local GPUs**, **LiteLLM (100+ providers)**, or **any custom CLI**. Works with any language, any alert tool (or none), and any host.

![Agentic SRE](./assets/agentic-sre-diagram.jpg)

## Quick Start (2 Ways)

### Option 1 — Interactive CLI (Recommended)

```bash
# Zero-install with uvx:
uvx --from git+https://github.com/taishandev/agentic-sre agentic-sre setup

# Or install with pip:
pip install git+https://github.com/taishandev/agentic-sre
agentic-sre setup
```

*(Need LiteLLM for Bedrock / Vertex / Azure / 100+ providers? `pip install "agentic-sre[litellm] @ git+https://github.com/taishandev/agentic-sre"`)*

### Option 2 — Paste Into Your AI Coding Agent

Open **Antigravity**, **Claude Code**, **Codex**, or **Cursor** inside your repo and type:

```text
Set up https://github.com/taishandev/agentic-sre in this repo
```

Your agent reads [`AGENT_SETUP.md`](./AGENT_SETUP.md) / [`SKILL.md`](./skills/agentic-sre/SKILL.md), inspects your repo (including polyglot repos like Python + Rust and existing overlapping workflows), runs `agentic-sre setup`, helps wire Sentry or our built-in zero-vendor error reporter if you have no monitoring yet, and runs `agentic-sre doctor`.

---

## Use ANY LLM — Even Different Models Per Role

Configure `agents` in [`agentic-sre.json`](./agentic-sre.json). Every role (`fix`, `review`, `verify`) inherits `agents.default` and can override its own runner, model, endpoint, and API key env var — e.g. Fix with DeepSeek or Antigravity, Fresh Review with Claude or Codex, Verify with a fast/cheap model:

```json
{
  "agents": {
    "default": { "runner": "deepseek", "model": "deepseek-reasoner" },
    "fix": {},
    "review": { "runner": "claude", "model": "claude-sonnet-4-6" },
    "verify": { "runner": "openrouter", "model": "google/gemini-2.5-flash" }
  }
}
```

| `runner` | Runs via | Required GitHub Secret |
| :--- | :--- | :--- |
| **`claude`** | `anthropics/claude-code-action@v1` *(install [Claude GitHub App](https://github.com/apps/claude))* | `CLAUDE_CODE_OAUTH_TOKEN` *(Claude subscription via `claude setup-token`)* **or** `ANTHROPIC_API_KEY` |
| **`antigravity`** | Official headless Google Antigravity CLI (`agy -p`) | `GEMINI_API_KEY` *(optional `model` slug)* |
| **`codex`** | Official `openai/codex-action@v1` | `OPENAI_API_KEY` |
| **`deepseek` / `openrouter` / `gemini` / `openai` / `groq` / `together` / `ollama`** | Built-in zero-dependency OpenAI-compatible tool-calling loop | `DEEPSEEK_API_KEY`, `OPENROUTER_API_KEY`, `GEMINI_API_KEY`, `OPENAI_API_KEY`, etc. *(none for local Ollama)* |
| **`openai-compat`** | Any custom `/v1/chat/completions` URL (`base_url` + `model` + `api_key_env`) — vLLM, Modal, self-hosted | Your `api_key_env` *(or `LLM_API_KEY`)* |
| **`litellm`** | 100+ providers via `litellm` (AWS Bedrock, Vertex AI, Azure, Anthropic, Kimi, Qwen, etc.) | Provider env vars / `LLM_API_KEY` |
| **`custom`** | Any CLI agent (`opencode`, `aider`, etc.) via `custom_cmd` reading `$SRE_PROMPT_FILE` | `CUSTOM_API_KEY` / `LLM_API_KEY` |

---

## How the Loop Works

1. **Prod Issue** — An alert opens a GitHub Issue labeled `incident` (via Sentry, Datadog, PostHog, BetterStack, Grafana, CloudWatch, our built-in zero-vendor error reporter in `snippets/`, or `sre-poll.yml`).
2. **Fix Agent** — Wakes in GitHub Actions with stack trace, recent commits, optional Render/Vercel/custom runtime logs (`agentic-sre fetch-logs`), and read-only MCPs. Writes a regression test, runs your test suite, and **opens a GitHub PR** — or escalates straight to **Slack / Discord / PagerDuty** if it's a vendor outage, missing secret, or infra issue.
3. **Review Agent (Fresh Context)** — Runs on every PR in a separate CI job with zero shared memory. Independently derives the root cause, checks for symptom-hiding, enforces deterministic guardrails (auto-close ban including `Fixes: #42`, protected paths, never false-positiving Linear/Jira IDs unless listed in `source.alert_prefixes`), and gates on a strict JSON verdict (`pass` / `comments` / `block`). Blocked incident PRs loop straight back to Fix Agent.
4. **Verification Agent (4-Layer Honest Verification)** — Waits until Render / custom deploy is actually live on `DEPLOYED_SHA`, then runs at **\$0 LLM cost** unless something fails:
   - **Frequent bugs / smoke tests:** watches exact error recurrence + post-deploy runtime logs (`log_cmd`, catching both the original bug and new crash spikes) + optional `smoke_cmd`. Clean -> **`✅ Verified`** + stamps a verified watermark + closes issue.
   - **Rare / scheduled bugs:** checks deploy health + runtime logs, never fakes `✅ Verified`, and closes under **`watching-recurrence`** ("fixed unless it comes back"). Because it stamps a verified timestamp watermark, `sre-poll` will **never** infinite-loop while Sentry stays unresolved — it only reopens if a strictly newer post-deploy event arrives.
   - **Failure / regression:** wakes Verification Agent to diagnose why and loops back to Fix Agent (or pages a human).

---

## Security & Production Guardrails

- **100% GitHub-native.** GitHub Issues + labels (`incident`, `agent-fix`, `attempt-1`, `fix-deployed`, `verified`, `watching-recurrence`, `needs-human`) are the entire state machine. Zero extra servers, zero database.
- **Human merges by default** (`policy.auto_merge: false`).
- **Hardened command allowlist.** Untrusted alert text can never drive arbitrary `python3`, `gh api`, shell chaining (`;`, `|`, `&&`, `` ` ``, `$()`), or edits to `.github/` / `repo.protected_paths`.
- **Conflict-safe on existing repos.** `agentic-sre setup` detects overlapping `code-review.yml` / `incident-*.yml` workflows and polyglot subdirs (e.g. Python + Rust) so you never double-fire or test the wrong language.
- **Anti-storm & turn caps.** Caps fix attempts per incident, caps incidents/hour, and enforces a ~25-turn escape hatch.

---

## GitHub Secrets Reference

| Secret | Required? | What it powers |
| :--- | :--- | :--- |
| *(Your chosen LLM secret)* | **Yes** | `CLAUDE_CODE_OAUTH_TOKEN`, `ANTHROPIC_API_KEY`, `GEMINI_API_KEY`, `OPENAI_API_KEY`, `DEEPSEEK_API_KEY`, `OPENROUTER_API_KEY`, or `LLM_API_KEY` |
| `SRE_WORKFLOW_TOKEN` | **Yes** *(for polling, non-Claude PR reviews & auto-loops)* | Fine-grained PAT (`actions: write`, `issues: write`, `pull_requests: write`) — GitHub blocks default `GITHUB_TOKEN` from chaining workflows |
| `SLACK_WEBHOOK_URL` / `DISCORD_WEBHOOK_URL` / `PAGERDUTY_ROUTING_KEY` | Optional | Mirrors incident updates and pages humans on `needs-human` |
| `SENTRY_READ_TOKEN` *(or `DD_API_KEY` + `DD_APP_KEY`)* | Optional | Read-only alert polling + Sentry MCP + post-deploy recurrence check |
| `RENDER_API_KEY` + `RENDER_SERVICE_IDS` *(or `VERCEL_TOKEN` + `VERCEL_PROJECT_ID`)* | Optional | Waits until Render services are live on the deployed SHA + feeds runtime/deploy logs to Fix Agent |

## CLI Commands & Tests

```bash
agentic-sre setup     # interactive onboarding wizard (--yes for non-interactive, --skip review,notify for modular)
agentic-sre doctor    # verify workflows, per-role LLM secrets, and healthcheck
python3 -m unittest discover -s tests -v
```

MIT Licensed — built by [@taishandev](https://x.com/taishandev).
