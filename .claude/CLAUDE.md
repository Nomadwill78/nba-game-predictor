# nba-game-predictor
Python model that projects NBA game margins and player props, with a static web page (index.html).

- Tests: `python -m unittest discover -s tests -t .` (needs httpx pandas nba_api requests)
- stats.nba.com does not answer GitHub's servers; game data and player props (espn_players.py) fall back to ESPN.
- Scheduled jobs: .github/workflows/ (fetch before tip-off, nightly tune). Database schema: supabase/schema.sql
- The fetcher runs many times a day; predictions for started games must not be overwritten.
