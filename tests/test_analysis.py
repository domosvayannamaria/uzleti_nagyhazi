from __future__ import annotations

import numpy as np
import pandas as pd

from greenestate.analysis import _bootstrap_median_diff, _ols_hc1, _spearman


def test_ols_hc1_recovers_known_coefficients():
    rng = np.random.default_rng(1)
    x = pd.DataFrame({"a": rng.normal(size=2000), "b": rng.integers(0, 2, 2000).astype(float)})
    y = 1.0 + 0.5 * x["a"].to_numpy() - 0.2 * x["b"].to_numpy() + rng.normal(scale=0.1, size=2000)
    table = _ols_hc1(y, x).set_index("term")
    assert abs(table.loc["a", "coef"] - 0.5) < 0.01
    assert abs(table.loc["b", "coef"] + 0.2) < 0.01
    assert table.loc["a", "ci_low"] < 0.5 < table.loc["a", "ci_high"]
    assert table.attrs["r2"] > 0.9
    assert abs(table.loc["b", "effect_pct"] - (np.exp(table.loc["b", "coef"]) - 1) * 100) < 1e-9


def test_bootstrap_and_spearman():
    diff, low, high = _bootstrap_median_diff(np.arange(100.0) + 10, np.arange(100.0), rounds=500)
    assert diff == 10 and low < 10 < high
    rho, n = _spearman(pd.Series(range(20)), pd.Series([v**3 for v in range(20)]))
    assert rho == 1.0 and n == 20
    rho, n = _spearman(pd.Series([1, 2]), pd.Series([2, 1]))
    assert np.isnan(rho) and n == 2
