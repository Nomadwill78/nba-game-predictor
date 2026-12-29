"""Nightly tuner: grade finished predictions and nudge the model weights.

Reads SUPABASE_URL and SUPABASE_SERVICE_ROLE_KEY from the environment.
Run `python scripts/update_weights.py --selftest` to check the math offline.
"""
import os
import sys
from datetime import datetime, timezone

import httpx

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import nba_common as nc  # noqa: E402

LR = 0.05
TIMEOUT = 15.0
DEFAULTS = {"net_rating_weight": 0.55, "home_court_edge": 1.8, "rest_penalty": 2.0, "injury_scale": 0.15}
BOUNDS = {
    "home_court_edge": (0.0, 6.0),
    "net_rating_weight": (0.2, 1.2),
    "rest_penalty": (0.0, 4.0),
    "injury_scale": (0.0, 0.4),
}
# Largest change any single weight may take in one run.
MAX_STEP = {"home_court_edge": 0.25, "net_rating_weight": 0.05, "rest_penalty": 0.25, "injury_scale": 0.01}
# Which stored model input each weight multiplies (None = constant 1).
FEATURES = {
    "home_court_edge": None,
    "net_rating_weight": "net_diff",
    "rest_penalty": "rest_sign",
    "injury_scale": "inj_diff",
}
FULL_CONFIDENCE_N = 20  # steps are scaled by n / 20 until the sample reaches this


def clamp(x, lo, hi):
    return max(lo, min(hi, x))


def model_prediction(r):
    """The model's own margin for a row. Since v4 the saved pick (predicted_margin)
    is anchored to the book's line, so the weights are tuned on the unanchored
    margin kept in weights_used.model_margin."""
    raw = (r.get("weights_used") or {}).get("model_margin")
    return float(raw) if raw is not None else float(r["predicted_margin"])


def compute_update(rows, weights, lr=LR):
    """Pure function: graded rows + current weights -> (new_weights, stats).

    Each row needs predicted_margin and actual_margin; weights_used may carry
    net_diff, rest_sign and inj_diff (stored by fetch_nba_games.py).
    Prediction = sum(weight_k * feature_k), so for error = actual - predicted
    the squared-error gradient step for each weight is
        lr * mean(error * feature) / mean(feature^2)
    (feature = 1 for home_court_edge). Weights whose feature is always zero
    in the batch are left alone. Steps shrink for small samples, are capped
    per run, and the results are clamped to BOUNDS.
    """
    n = len(rows)
    errors = [float(r["actual_margin"]) - model_prediction(r) for r in rows]
    mae = sum(abs(e) for e in errors) / n
    mean_err = sum(errors) / n
    shrink = min(1.0, n / FULL_CONFIDENCE_N)  # small slates take small steps

    def feature(r, key):
        if key is None:
            return 1.0
        v = (r.get("weights_used") or {}).get(key)
        return float(v) if v is not None else 0.0

    new = dict(weights)
    for name, key in FEATURES.items():
        xs = [feature(r, key) for r in rows]
        denom = sum(x * x for x in xs) / n
        if denom <= 1e-9:
            continue
        step = lr * (sum(e * x for e, x in zip(errors, xs)) / n) / denom
        step = clamp(step * shrink, -MAX_STEP[name], MAX_STEP[name])
        lo, hi = BOUNDS[name]
        new[name] = round(clamp(float(weights.get(name, DEFAULTS[name])) + step, lo, hi), 4)

    return new, {"n": n, "mae": round(mae, 3), "mean_error": round(mean_err, 3)}


# ---------------------------------------------------------------- Supabase ---

class Supabase:
    def __init__(self, url, key):
        self.base = f"{url.rstrip('/')}/rest/v1"
        self.headers = {"apikey": key, "Content-Type": "application/json"}
        if not key.startswith("sb_"):  # new sb_secret_ keys are not JWTs: apikey only
            self.headers["Authorization"] = f"Bearer {key}"

    def get(self, table, **params):
        r = httpx.get(f"{self.base}/{table}", params=params, headers=self.headers, timeout=TIMEOUT)
        r.raise_for_status()
        return r.json()

    def patch(self, table, match, body):
        r = httpx.patch(
            f"{self.base}/{table}", params=match,
            headers={**self.headers, "Prefer": "return=minimal"}, json=body, timeout=TIMEOUT,
        )
        r.raise_for_status()

    def upsert(self, table, on_conflict, body):
        r = httpx.post(
            f"{self.base}/{table}", params={"on_conflict": on_conflict},
            headers={**self.headers, "Prefer": "resolution=merge-duplicates,return=minimal"},
            json=body, timeout=TIMEOUT,
        )
        r.raise_for_status()


def latest_weights(db):
    try:
        rows = db.get("nba_model_weights", select="*", order="effective_date.desc", limit="1")
    except Exception as exc:  # noqa: BLE001
        print(f"WARNING: could not read nba_model_weights ({exc}); using defaults.", file=sys.stderr)
        return dict(DEFAULTS)
    weights = dict(DEFAULTS)
    if rows:
        for k in DEFAULTS:
            if rows[0].get(k) is not None:
                weights[k] = float(rows[0][k])
    return weights


def main():
    url = nc.clean_supabase_url(os.environ.get("SUPABASE_URL"))
    key = os.environ.get("SUPABASE_SERVICE_ROLE_KEY", "").strip()
    if not url or not key:
        print("ERROR: SUPABASE_URL and SUPABASE_SERVICE_ROLE_KEY must be set.", file=sys.stderr)
        return 1
    db = Supabase(url, key)

    rows = db.get(
        "nba_predictions",
        select="id,game_id,predicted_margin,actual_margin,weights_used",
        actual_margin="not.is.null",
        graded_at="is.null",
    )
    rows = [r for r in rows if r.get("predicted_margin") is not None]
    if not rows:
        print("No newly graded predictions; weights unchanged.")
        return 0

    old = latest_weights(db)
    new, stats = compute_update(rows, old)
    print(f"Graded {stats['n']} games: MAE={stats['mae']} mean_error={stats['mean_error']}")
    print(f"Weights: {old} -> {new}")

    now = datetime.now(timezone.utc)
    # Save the new weight snapshot first, then mark rows graded.
    db.upsert("nba_model_weights", "effective_date", {
        "effective_date": now.date().isoformat(),
        **new,
        "sample_size": stats["n"],
        "mae": stats["mae"],
        "notes": f"auto-tuned lr={LR}; mean_error={stats['mean_error']}",
    })
    failed = 0
    for r in rows:
        err = float(r["actual_margin"]) - float(r["predicted_margin"])
        try:
            db.patch("nba_predictions", {"id": f"eq.{r['id']}"},
                     {"margin_error": round(err, 2), "graded_at": now.isoformat()})
        except Exception as exc:  # noqa: BLE001
            failed += 1
            print(f"WARNING: could not mark {r.get('game_id')} graded ({exc}).", file=sys.stderr)
    if failed:
        print(f"ERROR: {failed} row(s) not marked graded.", file=sys.stderr)
        return 1
    print("Done.")
    return 0


def selftest():
    rows = [{"predicted_margin": 5.0, "actual_margin": 9.0,
             "weights_used": {"net_diff": 6.0, "rest_sign": 0, "inj_diff": 0}} for _ in range(40)]
    new, stats = compute_update(rows, dict(DEFAULTS))
    assert stats["n"] == 40 and stats["mae"] == 4.0 and stats["mean_error"] == 4.0, stats
    assert new["home_court_edge"] > DEFAULTS["home_court_edge"], new
    assert new["net_rating_weight"] > DEFAULTS["net_rating_weight"], new
    assert new["rest_penalty"] == DEFAULTS["rest_penalty"], new  # no rest data
    assert new["injury_scale"] == DEFAULTS["injury_scale"], new  # no injury data
    print("selftest OK:", new)


if __name__ == "__main__":
    if "--selftest" in sys.argv:
        selftest()
    else:
        sys.exit(main())
