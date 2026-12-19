# Supabase prediction logging + weight tuning — setup

How it works:

1. **Pre-tipoff** (`pre-tipoff-fetcher.yml`, 22:00 UTC): `fetch_nba_games.py`
   projects margins using `weights.json`, writes `games_today.json`, and logs
   each prediction to the `nba_predictions` table in Supabase (duplicates by
   `game_id` are ignored, so re-runs never overwrite a logged prediction).
2. **Morning after** (`tune-nba-weights.yml`, 11:00 UTC ≈ 5 AM CST):
   `scripts/fetch_actuals.py` pulls final scores and fills in
   `actual_margin`; `scripts/update_weights.py` grades ungraded predictions,
   computes MAE, applies a small bounded adjustment to `home_court_edge`,
   records a new row in `nba_model_weights`, and commits an updated
   `weights.json`.
3. **Site**: `index.html` loads `weights.json` on startup and sets the
   sliders from it, falling back to the hardcoded defaults if it's missing.

Margins are home-team perspective throughout (positive = home team wins by
that many). `rest_penalty` is stored as a positive magnitude; the UI slider
shows it negative.

## One-time setup

### 1. Create the tables

In your Supabase project: **Dashboard → SQL Editor → New query**, paste the
contents of [`supabase/schema.sql`](supabase/schema.sql), and run it. It
creates `nba_predictions` and `nba_model_weights`, enables Row Level
Security with no public policies (service-role access only), and seeds the
weights row from the site defaults (net 1.0, home edge 2.5, rest 2.0).
It's idempotent — safe to re-run.

### 2. Add GitHub Actions secrets

In the GitHub repo: **Settings → Secrets and variables → Actions → New
repository secret**. Add both:

| Secret | Where to find it |
| --- | --- |
| `SUPABASE_URL` | Supabase Dashboard → Project Settings → API → Project URL |
| `SUPABASE_SERVICE_ROLE_KEY` | Supabase Dashboard → Project Settings → API → `service_role` key |

> **Never put the service-role key in Vercel env vars or any browser code.**
> It bypasses Row Level Security and grants full database access. It belongs
> only in GitHub Actions secrets, where the Python jobs use it server-side.
> The static site needs no keys at all — it reads `weights.json`.

Until the secrets are set, every job logs a warning and skips the Supabase
steps; the existing JSON pipeline keeps working unchanged.

## Verification

1. **Prediction logging**: GitHub → Actions → *Pre-Tipoff NBA Fetcher* →
   *Run workflow*. Then check Supabase → Table Editor → `nba_predictions`:
   one row per game on today's slate, `predicted_margin` filled,
   `actual_margin`/`graded_at` null. (On a day with no games, expect no rows.)
2. **Grading + tuning**: the next morning (or any time after games are
   final), run Actions → *Tune NBA Predictor Weights* → *Run workflow*.
   Check: `actual_margin`, `margin_error`, and `graded_at` are populated on
   yesterday's rows; a new row appears in `nba_model_weights` with `mae` and
   `sample_size`; and the workflow commits an updated `weights.json`.
3. **Site**: reload the page — the sliders should reflect `weights.json`.

## Notes

- Only `home_court_edge` is auto-tuned (learning rate 0.05 on mean signed
  error, clamped 0–6). Net-rating weight and rest penalty are carried
  forward within clamps until there's a signal that isolates them.
- `fetch_actuals.py` defaults to yesterday in America/Chicago; pass a date
  to backfill: `python scripts/fetch_actuals.py 2026-12-18`.
- GitHub cron is UTC and doesn't shift for daylight saving, so the tune job
  runs at 5 AM CST / 6 AM CDT year-round at 11:00 UTC.
