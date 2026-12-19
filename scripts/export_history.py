"""Export model performance history to model_history.json for the web page.

Reads SUPABASE_URL and SUPABASE_SERVICE_ROLE_KEY from the environment.
The page is static and the tables are private, so this snapshot is how the
"Model Performance" tab gets its data. `--selftest` checks the math offline.
"""
import json
import os
import sys
from collections import defaultdict
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import nba_common as nc  # noqa: E402

OUTPUT_FILE = "model_history.json"
PROP_LOOKBACK_DAYS = 90
WEIGHT_KEYS = ["net_rating_weight", "home_court_edge", "rest_penalty", "injury_scale"]


def _mean(xs):
    return round(sum(xs) / len(xs), 3) if xs else None


def _game_stats(rows):
    """MAE summary for a list of graded prediction rows."""
    model = [abs(float(r["actual_margin"]) - float(r["predicted_margin"])) for r in rows]
    both = [r for r in rows if r.get("market_margin") is not None]
    return {
        "n": len(rows),
        "model_mae": _mean(model),
        "market_n": len(both),
        # Same games, so model and market are compared like for like.
        "model_mae_on_market": _mean([abs(float(r["actual_margin"]) - float(r["predicted_margin"])) for r in both]),
        "market_mae": _mean([abs(float(r["actual_margin"]) - float(r["market_margin"])) for r in both]),
    }


def build_history(weight_rows, pred_rows, prop_rows, now=None):
    """Pure function: raw table rows -> the JSON document the page reads."""
    now = now or datetime.now(timezone.utc)
    graded = [r for r in pred_rows
              if r.get("actual_margin") is not None and r.get("predicted_margin") is not None]

    by_day = defaultdict(list)
    for r in graded:
        by_day[r["game_date"]].append(r)
    daily = []
    for day in sorted(by_day):
        st = _game_stats(by_day[day])
        daily.append({
            "date": day, "n": st["n"],
            # Both lines use only games that have a market spread, so they compare fairly.
            "model_mae": st["model_mae_on_market"] if st["market_n"] else st["model_mae"],
            "market_mae": st["market_mae"],
        })

    weights = [
        {"date": w["effective_date"], **{k: w.get(k) for k in WEIGHT_KEYS},
         "mae": w.get("mae"), "sample_size": w.get("sample_size")}
        for w in sorted(weight_rows, key=lambda w: w["effective_date"])
    ]

    props = {}
    by_stat = defaultdict(list)
    for r in prop_rows:
        if r.get("actual") is not None and r.get("projection") is not None:
            by_stat[r["stat"]].append(float(r["actual"]) - float(r["projection"]))
    for stat, errs in sorted(by_stat.items()):
        props[stat] = {"n": len(errs), "mae": _mean([abs(e) for e in errs]), "bias": _mean(errs)}

    return {
        "generated_at": now.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "totals": _game_stats(graded),
        "daily": daily,
        "weights": weights,
        "props": props,
    }


def main():
    cfg = nc.supabase_config()
    if cfg is None:
        print("ERROR: SUPABASE_URL and SUPABASE_SERVICE_ROLE_KEY must be set.", file=sys.stderr)
        return 1
    since = (datetime.now(timezone.utc) - timedelta(days=PROP_LOOKBACK_DAYS)).date().isoformat()
    weights = nc.sb_get_all(cfg, "nba_model_weights", select="*", order="effective_date.asc")
    preds = nc.sb_get_all(cfg, "nba_predictions", select="game_date,predicted_margin,actual_margin,market_margin",
                      actual_margin="not.is.null", order="game_date.asc")
    props = nc.sb_get_all(cfg, "nba_prop_predictions", select="stat,projection,actual",
                      actual="not.is.null", game_date=f"gte.{since}", order="game_date.asc")
    doc = build_history(weights, preds, props)
    with open(OUTPUT_FILE, "w") as f:
        json.dump(doc, f, indent=2)
    t = doc["totals"]
    print(f"Wrote {OUTPUT_FILE}: {t['n']} graded games, model MAE {t['model_mae']}, "
          f"market MAE {t['market_mae']} (on {t['market_n']} games); props {doc['props']}")
    return 0


def selftest():
    preds = [
        {"game_date": "2026-12-01", "predicted_margin": 5, "actual_margin": 9, "market_margin": 7},
        {"game_date": "2026-12-01", "predicted_margin": -3, "actual_margin": -3, "market_margin": None},
        {"game_date": "2026-12-02", "predicted_margin": 2, "actual_margin": -2, "market_margin": 1},
    ]
    doc = build_history([{"effective_date": "2026-12-02", "net_rating_weight": 0.66}], preds,
                        [{"stat": "PTS", "projection": 20, "actual": 25}])
    assert doc["totals"]["n"] == 3 and doc["totals"]["market_n"] == 2, doc["totals"]
    assert doc["totals"]["model_mae_on_market"] == 4.0 and doc["totals"]["market_mae"] == 2.5, doc["totals"]
    assert doc["props"]["PTS"] == {"n": 1, "mae": 5.0, "bias": 5.0}, doc["props"]
    print("selftest OK")


if __name__ == "__main__":
    if "--selftest" in sys.argv:
        selftest()
    else:
        sys.exit(main())
