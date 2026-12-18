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
    print("Pre-tipoff team and player prop pipeline completed successfully.")
