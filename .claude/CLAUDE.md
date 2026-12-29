# nba-game-predictor
Python model that projects NBA game margins and player props, with a static web page (index.html).

- Tests: `python -m unittest discover -s tests -t .` (needs httpx pandas nba_api requests)
- stats.nba.com does not answer GitHub's servers; game data and player props (espn_players.py) fall back to ESPN.
- Scheduled jobs: .github/workflows/ (fetch before tip-off, nightly tune). Database schema: supabase/schema.sql
- The fetcher runs many times a day; predictions for started games must not be overwritten.
- Bet tracker: bet_tracker.py (pure logic), scripts/paper_bets.py (daily $10 game + $10 3-player paper parlay + $10 each 4/5/6-player parlays, one player per game, slate keys :paper:parlay4..6; locked at first tip), scripts/grade_bets.py (nightly), table nba_bets, private page tracker.html (not linked from index.html) decrypts bet_history.enc.json with the TRACKER_PASSWORD secret (scripts/encrypt_bets.js); repo and logs are public, so never commit or print bets in plain text. Parlay odds are estimates (no prop price source yet).
- Skip rule: the daily game bet skips games where proj_margin and the book margin (spread, else no-vig moneyline) are more than bet_tracker.MAX_MODEL_BOOK_GAP (6) pts apart, until injuries are modeled.
- Market anchoring (v4): game picks = book margin (spread, else no-vig moneyline) + nba_common.MARKET_ANCHOR_K x (model - book). games_today.json keeps model_margin (raw) beside proj_margin (anchored); update_weights.py tunes on weights_used.model_margin; skip rule compares the raw model margin with the book. scripts/benchmark_market.py reports the walk-forward k fit.
- Value rule: practice parlays go in only when model_prob beats the book's implied chance (bet_tracker.value_parlays, MIN_PARLAY_EDGE); legs use real book_odds when a pick carries them, else the estimate, which can never pass. picks.js marks parlays VALUE / NO VALUE / NO BOOK PRICE.
- Prop prices (free): scripts/fetch_prop_prices.py + odds_api.py read player_points from The Odds API free plan (ODDS_API_KEY secret, 500 credits/mo, 1 credit per game, once a day, cached in prop_prices.json). Quota guard: keep last 10%, pace by days left, max 16/day. Rows get book_props; picks.js uses the over at the book line as a priced leg when the model beats it. No key = estimates only.
