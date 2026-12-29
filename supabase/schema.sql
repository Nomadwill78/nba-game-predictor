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
  net_rating_weight  numeric default 0.55,
  home_court_edge    numeric default 1.8,
  rest_penalty       numeric default 2.0,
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

-- Let the secret key (service_role) read and write these tables. Some newer
-- Supabase projects do not grant this automatically.
grant usage on schema public to service_role;
grant select, insert, update, delete on public.nba_predictions, public.nba_model_weights, public.nba_prop_predictions to service_role;
grant usage, select on all sequences in schema public to service_role;

-- v3: bet tracker. One row per bet: the daily paper slate (source 'auto', one
-- game bet and one 3-player parlay) and any bets logged by hand (source 'manual').
-- legs holds each pick with the model's chance, the price and, once graded, its result.
create table if not exists public.nba_bets (
  id              bigserial primary key,
  bet_date        date not null,
  kind            text not null check (kind in ('game', 'parlay')),
  mode            text not null default 'paper' check (mode in ('paper', 'real')),
  source          text not null default 'auto' check (source in ('auto', 'manual')),
  slate_key       text unique,              -- 'YYYY-MM-DD:paper:game' for the auto slate; null for manual bets
  label           text,
  stake           numeric not null check (stake > 0),
  legs            jsonb not null default '[]'::jsonb,
  model_prob      numeric,                  -- model's chance the whole bet wins
  book_odds       int,                      -- American odds (estimated when odds_estimated)
  book_prob       numeric,                  -- chance implied by book_odds, book's cut included
  decimal_odds    numeric,                  -- total return per $1 if it wins
  odds_estimated  boolean not null default false,
  edge            numeric,                  -- model_prob - book_prob (null when odds are estimated)
  status          text not null default 'pending' check (status in ('pending', 'won', 'lost', 'void')),
  payout          numeric,                  -- total returned, stake included (0 when lost)
  profit          numeric,
  graded_at       timestamptz,
  notes           text,
  created_at      timestamptz default now(),
  updated_at      timestamptz default now()
);
create index if not exists nba_bets_bet_date_idx on public.nba_bets (bet_date);
alter table public.nba_bets enable row level security;
grant select, insert, update, delete on public.nba_bets to service_role;
grant usage, select on all sequences in schema public to service_role;

-- v4: price log (Phase 1, closing line tracking). One row per game per
-- snapshot, saved before tip-off by scripts/capture_odds.py. The last row
-- before tip_time is the closing line.
create table if not exists public.nba_price_log (
  id              bigserial primary key,
  event_id        text not null,
  game_date       date not null,            -- US Eastern date of tip-off
  tip_time        timestamptz not null,
  home            text not null,
  away            text not null,
  book            text,                     -- the book ESPN shows (DraftKings)
  home_ml         int,
  away_ml         int,
  home_spread     numeric,                  -- expected home margin (4.5 = home favored by 4.5)
  total           numeric,
  captured_at     timestamptz not null,
  minutes_to_tip  numeric,
  unique (event_id, captured_at)
);
create index if not exists nba_price_log_game_date_idx on public.nba_price_log (game_date);
alter table public.nba_price_log enable row level security;
grant select, insert, update, delete on public.nba_price_log to service_role;
grant usage, select on all sequences in schema public to service_role;

-- v4: closing price and closing line value on each bet (game bets for now).
alter table public.nba_bets add column if not exists close_odds int;      -- closing American odds for our side
alter table public.nba_bets add column if not exists close_prob numeric;  -- no-vig closing chance for our side
alter table public.nba_bets add column if not exists clv numeric;         -- decimal odds we got x close_prob - 1

-- v5: label each price and record when the start was seen, so a late tip-off
-- never gets an in-game price graded as the close. tip_time is the listed
-- start (UTC); the close is the last 'pre' price before ESPN showed the game started.
alter table public.nba_price_log add column if not exists snapshot_type text not null default 'snapshot'
  check (snapshot_type in ('open', 'snapshot', 'close'));
alter table public.nba_price_log add column if not exists espn_state text;          -- ESPN status when saved ('pre')
alter table public.nba_price_log add column if not exists start_seen_at timestamptz; -- on the close row: first run that saw the game started

-- v5: the book's player points line (free Odds API plan), saved by
-- scripts/fetch_prop_prices.py, so projections can be graded against real lines.
alter table public.nba_prop_predictions add column if not exists book_line  numeric;
alter table public.nba_prop_predictions add column if not exists book_over  int;
alter table public.nba_prop_predictions add column if not exists book_under int;
alter table public.nba_prop_predictions add column if not exists book       text;
