# Phase 0: Baseline repair — design

**Date:** 2026-12-01 · **Roadmap:** `2026-12-01-backend-roadmap-design.md`, Phase 0 · **Status:** In review (PR)

## Goal

A known-good starting point: AI pointed at a model OpenRouter still serves, the docs
describe what is really deployed, CI can actually run the suite, and the production
settings import nothing that is not installed.

## What changes

| Item | Change | Why |
|---|---|---|
| Default AI model | `google/gemini-2.5-flash` (`config/settings/base.py`); data migration `ai/0015` replaces only the retired `google/gemini-2.0-flash-001` in `AIProviderConfig.current_model` | D13. A stored choice the platform admin made on purpose (production: `google/gemini-2.5-flash-lite`) is left alone. |
| `refresh_ai_summaries` | Prints `Refreshed N …; M failed.` and counts only successes | It used to say "Refreshed N" when every AI call had failed. |
| `/health/` | Reports the outcome of the last OpenRouter call | So a rejected key (HTTP 401, seen on 1 Dec) is visible without reading logs. |
| `sentry-sdk` | Added to the dependencies | `config/settings/production.py` imports it when `SENTRY_DSN` is set; without the package that import crashed at boot. |
| CI | A `postgres:16` service plus `DATABASE_URL`/`DJANGO_SECRET_KEY` env | The suite runs on Postgres like production; CI had no database, so every DB test errored. |
| `DEPLOY.md` | New "What is actually deployed (verified 1 Dec 2026)" section; escalation cron is `*/5` (Railway minimum); `DJANGO_OPENROUTER_API_KEY` everywhere; honest refresh-count text | The September notes contradicted each other and named a variable the code never read. |
| `CLAUDE.md` / `AGENTS.md` | Plan pointer → the roadmap; `ai` and `care_plans` apps described; `platform_admin` has the AI-config API; the workflow list includes `care_plan_review`/`care_plan_missing`; stale state paragraph and counts replaced | Truth pass. |
| Postman (web) | Info text: "Invite Staff" (not "Onboard Staff"), `template_id` (not `preset_id`), readings under "Readings & Risk"; added `Get Current Medications` / `Get Current Notes` to Care Plans | Stale descriptions; the two requests existed only in the mobile collection. |
| `scripts/postman.py` | Small helper every later phase uses to add requests idempotently | Roadmap rule 5: Postman in the same change. |

## Not done here (and why)

- **A real AI call with a working key.** The key on Railway and the local key were both
  rejected (401) on 1 Dec. The user must set a new `DJANGO_OPENROUTER_API_KEY` on Railway
  `web` (the crons reference it). The code path is unchanged and covered by tests that stub
  the provider; `/health/` will show the outcome of the first real call.
- **The escalation cron** was created in the Railway dashboard on 1 Dec by the user
  (`*/5`). Nothing in the repo creates Railway services.

## Builder's calls

- **Proposals P1–P6 are adopted as recommended** (the user delegated them on 1 Dec):
  P1 alert emails with the quota safeguards (Phase 7), P2 one branch + one PR per phase
  (stacked, the user merges), P3 nutrition logging as late Phase 14, P4 strict email
  validation, P5 platform bounds only from the in-code guideline table, P6 mobile refresh
  tokens in the body when `X-Client-Type: mobile`.
- **The escalation cron runs every 5 minutes**, not every minute, because that is Railway's
  minimum. Acceptable until Phase 2 moves it to Celery beat, since the tier is computed
  from the clock.

## Verification

`uv run pytest`, `ruff check`, `mypy momcare_platform`, `lint-imports` — results in the PR.
