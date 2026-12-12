# REVIEW.md (Starter Template)

Copy this to your repo root as `REVIEW.md` and customize it for your codebase.
Both humans and the fresh-context Review Agent enforce these rules on every PR. A broken **Hard Rule** blocks merge.

## Hard rules

- **Auth & permissions:** Never weaken authentication, authorization, rate-limiting, or input validation to make an error stop firing.
- **Secrets & config:** Never hardcode credentials or read secrets outside your config module.
- **Database migrations:** Schema changes require a reversible migration (or explicit safety note).
- **Tests:** Every bug fix needs a regression test that fails without the fix. Never delete or skip existing tests to pass CI.
- **Error handling:** Never swallow exceptions with empty/broad `catch` blocks just to silence alerts.
- **Incidents:** Never put closing keywords (`Fixes #N`, `Closes PROJ-42`) before an incident or alert ID — use `Incident: #<n>`.

## Also check

- Prefer small, local diffs over opportunistic refactors during incident fixes.
- Update docs/comments whenever public behavior or invariants change.
