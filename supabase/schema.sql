-- Supabase schema for the NBA predictor feedback loop.
-- Run in the Supabase SQL editor. Safe to re-run (also upgrades older versions).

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
-- v2: market line (expected home margin) and which model version made the pick.
alter table public.nba_predictions add column if not exists market_margin numeric;
alter table public.nba_predictions add column if not exists model_version text;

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
-- v2: tunable weight for the injury adjustment.
alter table public.nba_model_weights add column if not exists injury_scale numeric default 0.15;

-- v2: per-player stat projections, graded against box scores.
create table if not exists public.nba_prop_predictions (
  id          bigserial primary key,
  game_date   date not null,
  player_id   bigint not null,
  player      text,
  team        text,
  opp         text,
  stat        text not null,          -- PTS | REB | AST
  proj_min    numeric,
  projection  numeric,
  actual      numeric,                -- null until graded (or if the player did not play)
  error       numeric,                -- actual - projection
  graded_at   timestamptz,
  created_at  timestamptz default now(),
  unique (game_date, player_id, stat)
);

-- These tables are written only with the service-role/secret key (which bypasses RLS).
-- Enabling RLS with no policies keeps them closed to the anon/publishable keys.
alter table public.nba_predictions      enable row level security;
alter table public.nba_model_weights    enable row level security;
alter table public.nba_prop_predictions enable row level security;
