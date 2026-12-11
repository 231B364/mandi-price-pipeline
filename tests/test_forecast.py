from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from mandi.forecast import (backtest_cutoffs, future_frame, mape, naive_last, ridge_direct,
                            seasonal_naive_7, summarise)


def make_frame(n=800, seed=0, with_signal=True):
    rng = np.random.default_rng(seed)
    ds = pd.date_range("2023-01-01", periods=n, freq="D")
    arr = np.log(500) + 0.3 * np.sin(np.arange(n) / 30) + rng.normal(0, 0.05, n)
    arr_roll = pd.Series(arr).rolling(7, min_periods=1).mean()
    ly = np.log(2000) - (0.5 * (arr_roll.shift(10).bfill() - np.log(500)) if with_signal else 0) \
        + np.cumsum(rng.normal(0, 0.01, n))
    y = np.exp(ly)
    y[rng.random(n) < 0.1] = np.nan          # missing days
    return pd.DataFrame({"ds": ds, "y": y, "arr_roll": arr_roll, "arr_feat": arr_roll.shift(14)})


def test_mape_ignores_zero_and_missing_actuals():
    assert mape(np.array([100, 0, np.nan, 200]), np.array([110, 5, 1, 180])) == pytest.approx(10.0)


def test_backtest_cutoffs_are_non_overlapping_and_end_at_last_date():
    last = pd.Timestamp("2026-12-11")
    cuts = backtest_cutoffs(last, horizon=14, folds=3)
    assert cuts == [last - pd.Timedelta(days=42), last - pd.Timedelta(days=28), last - pd.Timedelta(days=14)]


def test_naive_uses_last_observed_value():
    f = make_frame(100)
    f.loc[f.index[-3:], "y"] = np.nan
    fut = future_frame(f, 5, 14)
    assert np.allclose(naive_last(f, fut), f["y"].dropna().iloc[-1])


def test_seasonal_naive_repeats_last_week():
    f = make_frame(60).assign(y=lambda d: np.arange(len(d), dtype=float) + 1)
    fut = future_frame(f, 7, 14)
    assert list(seasonal_naive_7(f, fut)) == list(f["y"].iloc[-7:])


def test_future_frame_uses_only_known_arrivals():
    f = make_frame(100)
    fut = future_frame(f, 14, 14)
    # feature for last+h is arr_roll at last+h-14, i.e. inside the observed data
    expected = f["arr_roll"].iloc[-14:].to_numpy()
    assert np.allclose(fut["arr_feat"].to_numpy(), expected)


def test_ridge_beats_naive_when_arrivals_carry_signal():
    f = make_frame(1100, seed=3)
    errs = {"naive": [], "ridge": []}
    for cutoff in backtest_cutoffs(f["ds"].max(), 14, 6):
        train, test = f[f["ds"] <= cutoff], f[(f["ds"] > cutoff) & (f["ds"] <= cutoff + pd.Timedelta(days=14))]
        fut = test[["ds", "arr_feat"]].reset_index(drop=True)
        errs["naive"].append(mape(test["y"].to_numpy(), naive_last(train, fut)))
        errs["ridge"].append(mape(test["y"].to_numpy(), ridge_direct(train, fut)))
    assert np.mean(errs["ridge"]) < np.mean(errs["naive"])


def test_summarise_flags_one_best_model_per_series():
    rows = []
    for model, err in [("naive_last", 0.10), ("ridge_direct", 0.05)]:
        for d in range(10):
            rows.append(dict(run_id="r", commodity="Onion", state="S", market="M", model=model,
                             fold=1, y=100.0, yhat=100.0 * (1 + err)))
    m = summarise(pd.DataFrame(rows))
    assert m.loc[m["is_best"], "model"].tolist() == ["ridge_direct"]
    assert m.loc[m["model"] == "ridge_direct", "improvement_vs_naive_pct"].iloc[0] == pytest.approx(50.0)
