import unittest

from tests import _path  # noqa: F401
import update_weights as uw


def rows(n, pred, actual, **feat):
    return [{"predicted_margin": pred, "actual_margin": actual, "weights_used": dict(feat)} for _ in range(n)]


class ComputeUpdateTests(unittest.TestCase):
    def test_underprediction_raises_home_edge_and_net_weight(self):
        new, stats = uw.compute_update(rows(40, 5, 9, net_diff=6.0), dict(uw.DEFAULTS))
        self.assertGreater(new["home_court_edge"], uw.DEFAULTS["home_court_edge"])
        self.assertGreater(new["net_rating_weight"], uw.DEFAULTS["net_rating_weight"])
        self.assertEqual((stats["n"], stats["mae"], stats["mean_error"]), (40, 4.0, 4.0))

    def test_overprediction_lowers_weights(self):
        new, _ = uw.compute_update(rows(40, 9, 5, net_diff=6.0), dict(uw.DEFAULTS))
        self.assertLess(new["home_court_edge"], uw.DEFAULTS["home_court_edge"])

    def test_tunes_on_the_unanchored_model_margin(self):
        # The saved pick is anchored to the line; the tuner must use the model's own margin.
        row = {"predicted_margin": 9.0, "actual_margin": 9.0,
               "weights_used": {"net_diff": 6.0, "rest_sign": 0, "inj_diff": 0, "model_margin": 5.0}}
        self.assertEqual(uw.model_prediction(row), 5.0)
        _, stats = uw.compute_update([row] * 40, dict(uw.DEFAULTS))
        self.assertEqual(stats["mean_error"], 4.0)
        self.assertEqual(uw.model_prediction({"predicted_margin": 3.0}), 3.0)

    def test_untouched_when_feature_absent(self):
        new, _ = uw.compute_update(rows(40, 5, 9, net_diff=6.0), dict(uw.DEFAULTS))
        self.assertEqual(new["rest_penalty"], uw.DEFAULTS["rest_penalty"])
        self.assertEqual(new["injury_scale"], uw.DEFAULTS["injury_scale"])

    def test_rest_and_injury_learn_when_present(self):
        data = rows(40, 0, 3, rest_sign=1, inj_diff=10.0)
        new, _ = uw.compute_update(data, dict(uw.DEFAULTS))
        self.assertGreater(new["rest_penalty"], uw.DEFAULTS["rest_penalty"])
        self.assertGreater(new["injury_scale"], uw.DEFAULTS["injury_scale"])

    def test_small_sample_takes_smaller_step(self):
        small, _ = uw.compute_update(rows(2, 0, 4), dict(uw.DEFAULTS))
        big, _ = uw.compute_update(rows(40, 0, 4), dict(uw.DEFAULTS))
        d_small = small["home_court_edge"] - uw.DEFAULTS["home_court_edge"]
        d_big = big["home_court_edge"] - uw.DEFAULTS["home_court_edge"]
        self.assertTrue(0 < d_small < d_big)

    def test_step_is_capped_per_run(self):
        new, _ = uw.compute_update(rows(100, 0, 500, net_diff=5.0, inj_diff=50.0), dict(uw.DEFAULTS))
        for k, cap in uw.MAX_STEP.items():
            self.assertLessEqual(abs(new[k] - uw.DEFAULTS[k]), cap + 1e-9, k)

    def test_clamps_hold_at_both_ends(self):
        hi = {"net_rating_weight": 1.2, "home_court_edge": 6.0, "rest_penalty": 4.0, "injury_scale": 0.4}
        lo = {"net_rating_weight": 0.2, "home_court_edge": 0.0, "rest_penalty": 0.0, "injury_scale": 0.0}
        up, _ = uw.compute_update(rows(50, 0, 500, net_diff=5, rest_sign=1, inj_diff=5), hi)
        down, _ = uw.compute_update(rows(50, 0, -500, net_diff=5, rest_sign=1, inj_diff=5), lo)
        self.assertEqual(up, hi)
        self.assertEqual(down, lo)


if __name__ == "__main__":
    unittest.main()
