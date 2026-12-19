"""Nightly tuner: grade finished predictions and nudge the model weights.

Reads SUPABASE_URL and SUPABASE_SERVICE_ROLE_KEY from the environment.
Run `python scripts/update_weights.py --selftest` to check the math offline.
"""
import os
import sys
from datetime import datetime, timezone

import httpx

LR = 0.05
TIMEOUT = 15.0
DEFAULTS = {"net_rating_weight": 0.65, "home_court_edge": 2.5, "rest_penalty": 1.5}
BOUNDS = {
    "home_court_edge": (0.0, 6.0),
    "net_rating_weight": (0.2, 1.2),
    "rest_penalty": (0.0, 4.0),
}
# Largest change any single weight may take in one run.
MAX_STEP = {"home_court_edge": 0.25, "net_rating_weight": 0.05, "rest_penalty": 0.25}
FULL_CONFIDENCE_N = 20  # steps are scaled by n / 20 until the sample reaches this


def clamp(x, lo, hi):
    return max(lo, min(hi, x))


def compute_update(rows, weights, lr=LR):
    """Pure function: graded rows + current weights -> (new_weights, stats).

    Each row needs predicted_margin and actual_margin; weights_used may carry
    net_diff and rest_sign (stored by fetch_nba_games.py) for the gradients.
    Prediction = nrw * net_diff + hce + rest_penalty * rest_sign, so for
    error = actual - predicted the squared-error gradient steps are:
      hce  += lr * mean(error)
      nrw  += lr * mean(error * net_diff) / mean(net_diff^2)
      rest += lr * mean(error * rest_sign) / mean(rest_sign^2)
    """
    n = len(rows)
    errors = [float(r["actual_margin"]) - float(r["predicted_margin"]) for r in rows]
    mae = sum(abs(e) for e in errors) / n
    mean_err = sum(errors) / n
    shrink = min(1.0, n / FULL_CONFIDENCE_N)  # small slates take small steps

    def feature(r, key):
        wu = r.get("weights_used") or {}
        v = wu.get(key)
        return float(v) if v is not None else 0.0

    steps = {"home_court_edge": lr * mean_err}

    nd = [feature(r, "net_diff") for r in rows]
    nd_sq = sum(x * x for x in nd) / n
    if nd_sq > 1e-9:
        steps["net_rating_weight"] = lr * (sum(e * x for e, x in zip(errors, nd)) / n) / nd_sq

    rs = [feature(r, "rest_sign") for r in rows]
    rs_sq = sum(x * x for x in rs) / n
    if rs_sq > 1e-9:
        steps["rest_penalty"] = lr * (sum(e * x for e, x in zip(errors, rs)) / n) / rs_sq

    new = dict(weights)
    for name, step in steps.items():
        step = clamp(step * shrink, -MAX_STEP[name], MAX_STEP[name])
        lo, hi = BOUNDS[name]
        new[name] = round(clamp(float(weights[name]) + step, lo, hi), 4)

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
    url = os.environ.get("SUPABASE_URL", "").strip()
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
             "weights_used": {"net_diff": 6.0, "rest_sign": 0}} for _ in range(40)]
    new, stats = compute_update(rows, dict(DEFAULTS))
    assert stats["n"] == 40 and stats["mae"] == 4.0 and stats["mean_error"] == 4.0, stats
    assert new["home_court_edge"] > DEFAULTS["home_court_edge"], new
    assert new["net_rating_weight"] > DEFAULTS["net_rating_weight"], new
    assert new["rest_penalty"] == DEFAULTS["rest_penalty"], new  # no rest data
    # Clamps hold even with absurd errors and a tiny sample.
    wild = [{"predicted_margin": 0.0, "actual_margin": 500.0, "weights_used": {"net_diff": 5.0}}]
    n2, _ = compute_update(wild, {"net_rating_weight": 1.2, "home_court_edge": 6.0, "rest_penalty": 4.0})
    assert n2["home_court_edge"] == 6.0 and n2["net_rating_weight"] == 1.2, n2
    n3, _ = compute_update(
        [{"predicted_margin": 0.0, "actual_margin": -500.0, "weights_used": {"net_diff": 5.0}}] * 3,
        {"net_rating_weight": 0.2, "home_court_edge": 0.0, "rest_penalty": 0.0})
    assert n3["home_court_edge"] == 0.0 and n3["net_rating_weight"] == 0.2, n3
    print("selftest OK:", new)


if __name__ == "__main__":
    if "--selftest" in sys.argv:
        selftest()
    else:
        sys.exit(main())
