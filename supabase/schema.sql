-- NBA predictor: prediction logging + model weight history.
-- Run once in the Supabase SQL editor (Dashboard -> SQL Editor -> New query).
-- Idempotent: safe to re-run.
--
-- Row Level Security is enabled with NO policies for anon/authenticated,
-- so these tables are reachable only with the service-role key (which
-- bypasses RLS). Never expose that key in browser/Vercel code; it lives
-- only in GitHub Actions secrets. See SETUP.md.

create table if not exists public.nba_predictions (
    id               bigint generated always as identity primary key,
    game_id          text unique not null,
    game_date        date not null,
    home_team        text,
    away_team        text,
    home_net         numeric,
    away_net         numeric,
    home_b2b         boolean default false,
    away_b2b         boolean default false,
    predicted_margin numeric not null,
    actual_margin    numeric,
    margin_error     numeric,
    graded_at        timestamptz,
    created_at       timestamptz default now()
);

create table if not exists public.nba_model_weights (
    id                bigint generated always as identity primary key,
    effective_date    date,
    net_rating_weight numeric,
    home_court_edge   numeric,
    rest_penalty      numeric,
    sample_size       int,
    mae               numeric,
    notes             text,
    created_at        timestamptz default now()
);

alter table public.nba_predictions enable row level security;
alter table public.nba_model_weights enable row level security;

-- Seed weights matching the site defaults (index.html sliders):
-- net_rating_weight 1.0, home_court_edge 2.5, rest_penalty 2.0
-- (rest_penalty is stored as a positive magnitude; the UI slider is negative).
-- Only inserted when the table is empty, so re-running never duplicates it.
insert into public.nba_model_weights
    (effective_date, net_rating_weight, home_court_edge, rest_penalty, sample_size, mae, notes)
select current_date, 1.0, 2.5, 2.0, 0, null, 'Seed from site defaults'
where not exists (select 1 from public.nba_model_weights);
