import subprocess
import sys

def run_step(script_name):
    print(f"Running {script_name}...")
    result = subprocess.run([sys.executable, script_name], capture_output=False)
    if result.returncode != 0:
        print(f"Error executing {script_name} (exit code {result.returncode})")
        sys.exit(result.returncode)

if __name__ == "__main__":
    run_step("fetch_nba_games.py")
    run_step("fetch_player_props.py")
    # Real player points prices (free Odds API plan); extra, never stops the run.
    subprocess.run([sys.executable, "scripts/fetch_prop_prices.py"])
    # Odds snapshots are extra too (the evening captures come from capture-odds.yml).
    if subprocess.run([sys.executable, "scripts/capture_odds.py"]).returncode != 0:
        print("WARNING: odds capture failed; projections are still saved.")
    # Paper bets are extra: a problem there must not stop the projections.
    print("Running scripts/paper_bets.py...")
    if subprocess.run([sys.executable, "scripts/paper_bets.py"]).returncode != 0:
        print("WARNING: paper bets step failed; projections are still saved.")
    print("Pre-tipoff team and player prop pipeline completed successfully.")
