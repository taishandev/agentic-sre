# Optional Real-Time Webhook Bridge (\$0/mo Cloudflare Worker)

Skip this completely if you're using GitHub Issues or `sre-poll.yml`. Deploy this only if you want **sub-second webhooks** from Sentry, Datadog, Render, Vercel, PostHog, BetterStack, or `curl` without touching your app's backend or database.

## 2-Minute Deploy

1. Edit `GITHUB_REPO` in `wrangler.jsonc`.
2. Deploy & set secrets:

```bash
cd webhook-worker
npx wrangler deploy
npx wrangler secret put GITHUB_TOKEN         # Fine-grained PAT (issues:write, actions:write)
npx wrangler secret put WEBHOOK_SECRET       # Random secret for /webhook/generic & /webhook/deploy
npx wrangler secret put SENTRY_CLIENT_SECRET # Optional: Sentry Internal Integration secret
npx wrangler secret put DEPLOY_WEBHOOK_SECRET # Optional: Render Standard Webhooks whsec_...
```

## Endpoints

- `POST /webhook/generic` (`Authorization: Bearer <WEBHOOK_SECRET>`) — accepts any JSON `{source, external_id, title, url, culprit, stack_trace}` and opens an `incident` GitHub Issue.
- `POST /webhook/sentry` (`Sentry-Hook-Signature` HMAC verified) — turns Sentry alerts directly into `incident` GitHub Issues.
- `POST /webhook/deploy` (Bearer or Render Standard Webhooks HMAC verified) — dispatches `sre-verify.yml` on deploy completion.
