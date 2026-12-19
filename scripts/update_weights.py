"""Post-game grading and bounded weight update for the NBA predictor.

Pulls ungraded rows from nba_predictions (actual_margin populated,
graded_at null), computes MAE, applies a bounded step to the model
weights, marks the rows graded, inserts a new row into
nba_model_weights, and writes weights.json at the repo root (which
index.html and fetch_nba_games.py read).

Only home_court_edge is tuned (from mean signed error, lr 0.05, clamped
0-6); net_rating_weight and rest_penalty are carried forward within
their clamps until there is a signal that isolates them.

Margins are home-team perspective (positive = home team wins by that
margin); the home-court adjustment's sign depends on that convention.
rest_penalty is stored as a positive magnitude (the UI slider is negative).

No-ops with a warning if SUPABASE_URL / SUPABASE_SERVICE_ROLE_KEY are unset.
"""

import json
from datetime import date, datetime, timezone
from pathlib import Path

try:
    from scripts.supabase_client import get_client
except ImportError:  # run as `python scripts/update_weights.py`
    from supabase_client import get_client

REPO_ROOT = Path(__file__).resolve().parent.parent
WEIGHTS_FILE = REPO_ROOT / "weights.json"

# Matches the index.html slider defaults.
DEFAULT_WEIGHTS = {
    "net_rating_weight": 1.0,
    "home_court_edge": 2.5,
    "rest_penalty": 2.0,
}

LEARNING_RATE = 0.05


def clamp(val, low, high):
    return max(low, min(high, val))


def current_weights(client):
    rows = client.get(
        "nba_model_weights",
        params={"select": "*", "order": "id.desc", "limit": "1"},
    )
    return rows[0] if rows else dict(DEFAULT_WEIGHTS)


def write_weights_json(weights):
    payload = {
        "net_rating_weight": weights.get("net_rating_weight"),
        "home_court_edge": weights.get("home_court_edge"),
        "rest_penalty": weights.get("rest_penalty"),
        "effective_date": weights.get("effective_date"),
        "mae": weights.get("mae"),
        "sample_size": weights.get("sample_size"),
    }
    with open(WEIGHTS_FILE, "w") as f:
        json.dump(payload, f, indent=2)
        f.write("\n")
    print(f"Wrote {WEIGHTS_FILE.name}: {payload}")


def main():
    client = get_client()
    if client is None:
        return

    current = current_weights(client)

    rows = client.get(
        "nba_predictions",
        params={
            "select": "*",
            "actual_margin": "not.is.null",
            "graded_at": "is.null",
        },
    )
    if not rows:
        print("No ungraded predictions with actuals; keeping current weights.")
        # Still refresh weights.json so the site/pipeline see current values.
        write_weights_json(current)
        return

    errors = [
        float(r["actual_margin"]) - float(r["predicted_margin"]) for r in rows
    ]
    mae = sum(abs(e) for e in errors) / len(errors)
    mean_err = sum(errors) / len(errors)

    next_home = clamp(
        float(current["home_court_edge"]) + LEARNING_RATE * mean_err, 0.0, 6.0
    )
    next_net = clamp(float(current["net_rating_weight"]), 0.2, 1.2)
    next_rest = clamp(float(current["rest_penalty"]), 0.0, 4.0)

    graded_at = datetime.now(timezone.utc).isoformat()
    for r in rows:
        err = float(r["actual_margin"]) - float(r["predicted_margin"])
        client.patch(
            "nba_predictions",
            params={"id": f"eq.{r['id']}"},
            payload={"margin_error": err, "graded_at": graded_at},
        )

    new_weights = {
        "effective_date": date.today().isoformat(),
        "net_rating_weight": round(next_net, 4),
        "home_court_edge": round(next_home, 4),
        "rest_penalty": round(next_rest, 4),
        "sample_size": len(rows),
        "mae": round(mae, 4),
        "notes": f"Auto-tuned from {len(rows)} games",
    }
    client.post("nba_model_weights", new_weights)
    write_weights_json(new_weights)

    print(
        f"Graded {len(rows)} games; MAE {mae:.3f}; "
        f"home_court_edge {float(current['home_court_edge']):.3f} -> {next_home:.3f}"
    )


if __name__ == "__main__":
    main()
