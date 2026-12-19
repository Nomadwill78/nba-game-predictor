-- Supabase schema for the NBA predictor feedback loop.
-- Run in the Supabase SQL editor. Safe to re-run.

create table if not exists public.nba_predictions (
  id                       uuid primary key default gen_random_uuid(),
  game_date                date,
  game_id                  text unique,
  home_team                text,
  away_team                text,
  predicted_margin         numeric,
  predicted_home_win_prob  numeric,
  weights_used             jsonb,
  actual_home_score        int,
  actual_away_score        int,
  actual_margin            numeric,
  margin_error             numeric,
  graded_at                timestamptz,
  created_at               timestamptz default now()
);

create table if not exists public.nba_model_weights (
  id                 bigserial primary key,
  effective_date     date unique,
  net_rating_weight  numeric default 0.65,
  home_court_edge    numeric default 2.5,
  rest_penalty       numeric default 1.5,
  sample_size        int default 0,
  mae                numeric,
  notes              text,
  created_at         timestamptz default now()
);

-- These tables are written only with the service-role key (which bypasses RLS).
-- Enabling RLS with no policies keeps them closed to the anon/public API keys.
alter table public.nba_predictions  enable row level security;
alter table public.nba_model_weights enable row level security;
