"""Price forecasting with an honest backtest.

For each tracked (commodity, market) series:
  * rolling-origin backtest: k folds, each trains on data up to a cutoff and predicts the
    next `horizon_days`; scored with MAPE and MAE on days that actually reported
  * models compared:
      naive_last        tomorrow = last observed price
      seasonal_naive_7  same weekday last week
      prophet           Prophet on log price, yearly seasonality
      prophet_arrivals  Prophet + arrivals regressor (7-day mean of log arrivals,
                        lagged by the horizon so its future values are already known)
  * prediction intervals are empirical: the 10th-90th percentile of each model's own
    backtest percentage errors, so every model gets a comparable 80% band
  * the best model per series (lowest mean MAPE) is flagged is_best

Results are written to the `ml` schema: forecast_backtest, forecast_metrics, forecasts.
"""

from __future__ import annotations

import logging
import warnings
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Callable

import numpy as np
import pandas as pd

from . import db
from .config import Settings

log = logging.getLogger(__name__)

for noisy in ("cmdstanpy", "prophet", "prophet.plot"):
    logging.getLogger(noisy).setLevel(logging.WARNING)
    logging.getLogger(noisy).propagate = False

TRAIN_WINDOW_DAYS = 3 * 365


@dataclass
class Series:
    commodity: str
    state: str
    market: str
    frame: pd.DataFrame  # ds (daily calendar), y (NaN when not reported), arr_roll, arr_feat (= arr_roll lagged)
    has_arrivals: bool


# --------------------------------------------------------------------------- data
def select_series(con, commodities: list[str], per_commodity: int, min_history_days: int) -> pd.DataFrame:
    """Busiest markets per commodity over the last year that also have enough history."""
    return con.execute(
        """
        with stats as (
            select
                commodity, state, market,
                count(*) filter (where price_date > (select max(price_date) from marts.fct_daily_prices)
                                                    - interval 365 days) as recent_days,
                max(price_date) - min(price_date)                         as history_days
            from marts.fct_daily_prices
            where commodity in (select unnest(?::VARCHAR[]))
            group by 1, 2, 3
        )
        select commodity, state, market, recent_days, history_days
        from stats
        where history_days >= ?
        qualify row_number() over (partition by commodity order by recent_days desc, market) <= ?
        order by commodity, recent_days desc
        """,
        [commodities, min_history_days, per_commodity],
    ).df()


def load_series(con, commodity: str, state: str, market: str, lag_days: int) -> Series:
    df = con.execute(
        """
        select price_date as ds, modal_price as y, arrivals_tonnes
        from marts.fct_daily_prices
        where commodity = ? and state = ? and market = ?
        order by price_date
        """,
        [commodity, state, market],
    ).df()
    df["ds"] = pd.to_datetime(df["ds"])
    full = pd.DataFrame({"ds": pd.date_range(df["ds"].min(), df["ds"].max(), freq="D")})
    full = full.merge(df, on="ds", how="left")
    has_arrivals = full["arrivals_tonnes"].notna().mean() > 0.5
    log_arr = np.log1p(full["arrivals_tonnes"])
    roll = log_arr.rolling(7, min_periods=1).mean().ffill().bfill()
    full["arr_roll"] = roll
    full["arr_feat"] = roll.shift(lag_days)
    return Series(commodity, state, market, full[["ds", "y", "arr_roll", "arr_feat"]], has_arrivals)


def future_frame(frame: pd.DataFrame, horizon: int, lag_days: int) -> pd.DataFrame:
    """Dates after the data, with the arrivals feature. arr_feat(t) = arr_roll(t - lag), and
    t - lag <= last observed date whenever horizon <= lag, so no future information is needed."""
    last = frame["ds"].max()
    ds = pd.date_range(last + pd.Timedelta(days=1), periods=horizon, freq="D")
    roll = frame.set_index("ds")["arr_roll"]
    feat = [roll.get(d - pd.Timedelta(days=lag_days), np.nan) for d in ds]
    return pd.DataFrame({"ds": ds, "arr_feat": feat})


# ------------------------------------------------------------------------- models
ModelFn = Callable[[pd.DataFrame, pd.DataFrame], np.ndarray]


def naive_last(train: pd.DataFrame, future: pd.DataFrame) -> np.ndarray:
    last = train["y"].dropna().iloc[-1]
    return np.full(len(future), last, dtype=float)


def seasonal_naive_7(train: pd.DataFrame, future: pd.DataFrame) -> np.ndarray:
    y = train.set_index("ds")["y"].ffill()
    out = []
    for d in future["ds"]:
        back = d - pd.Timedelta(days=7)
        while back > y.index.max():
            back -= pd.Timedelta(days=7)
        out.append(y.get(back, y.iloc[-1]))
    return np.asarray(out, dtype=float)


def _prophet(train: pd.DataFrame, future: pd.DataFrame, with_arrivals: bool) -> np.ndarray:
    from prophet import Prophet  # imported lazily: heavy

    logging.getLogger("cmdstanpy").disabled = True  # cmdstanpy re-configures its logger on import

    t = train.dropna(subset=["y"]).copy()
    t = t[t["ds"] > t["ds"].max() - pd.Timedelta(days=TRAIN_WINDOW_DAYS)]
    t["y"] = np.log(t["y"])
    m = Prophet(yearly_seasonality=True, weekly_seasonality=False, daily_seasonality=False,
                changepoint_prior_scale=0.1, uncertainty_samples=0)
    cols = ["ds", "y"]
    if with_arrivals:
        m.add_regressor("arr_feat", standardize=True)
        t["arr_feat"] = t["arr_feat"].ffill().bfill()
        cols.append("arr_feat")
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        m.fit(t[cols])
    f = future[["ds"] + (["arr_feat"] if with_arrivals else [])].copy()
    if with_arrivals:
        f["arr_feat"] = f["arr_feat"].ffill().bfill()
    return np.exp(m.predict(f)["yhat"].to_numpy())


def prophet(train, future):
    return _prophet(train, future, with_arrivals=False)


def prophet_arrivals(train, future):
    return _prophet(train, future, with_arrivals=True)


RIDGE_FEATURES = ["mom_7", "mom_30", "dev_365", "arr_anom", "arr_trend", "season_dsin", "season_dcos"]


def _ridge_design(frame: pd.DataFrame) -> pd.DataFrame:
    """Per-day features known at the forecast origin (no look-ahead)."""
    ly = np.log(frame["y"]).ffill(limit=3)
    arr = frame["arr_roll"] if "arr_roll" in frame else pd.Series(np.nan, index=frame.index)
    has_arr = arr.notna().any()
    feats = pd.DataFrame({
        "ds": frame["ds"],
        "ly": np.log(frame["y"]),                       # observed only (origins / targets)
        "mom_7": ly - ly.shift(7),                      # 1-week momentum
        "mom_30": ly - ly.shift(30),                    # 1-month momentum
        "dev_365": ly - ly.rolling(365, min_periods=90).mean(),   # distance from 1-year norm
        "arr_anom": (arr - arr.rolling(90, min_periods=30).mean()) if has_arr else 0.0,  # supply vs normal
        "arr_trend": (arr - arr.shift(7)) if has_arr else 0.0,                           # supply direction
        "angle": 2 * np.pi * frame["ds"].dt.dayofyear / 365.25,
    })
    return feats


def _ridge_rows(feats: pd.DataFrame, origin_idx: np.ndarray, h: np.ndarray, horizon: int) -> np.ndarray:
    f = feats.iloc[origin_idx]
    target_angle = f["angle"].to_numpy() + 2 * np.pi * h / 365.25
    base = np.column_stack([
        f["mom_7"], f["mom_30"], f["dev_365"], f["arr_anom"], f["arr_trend"],
        np.sin(target_angle) - np.sin(f["angle"]), np.cos(target_angle) - np.cos(f["angle"]),
    ]).astype(float)
    hs = (h / horizon)[:, None]
    return np.column_stack([np.ones(len(h)), hs[:, 0], base, base * hs])


def ridge_direct(train: pd.DataFrame, future: pd.DataFrame, horizon: int = 14, alpha: float = 3.0) -> np.ndarray:
    """Direct multi-horizon ridge regression on log price *changes*.

    target = log y(t+h) - log y(t) for origins t and horizons h = 1..horizon, so the model
    predicts how far the price will move from today's level (it starts from naive_last and
    learns adjustments from momentum, mean reversion, arrivals anomalies and seasonality).
    """
    t = train[train["ds"] > train["ds"].max() - pd.Timedelta(days=TRAIN_WINDOW_DAYS + 365)].reset_index(drop=True)
    feats = _ridge_design(t)
    ly = feats["ly"].to_numpy()
    observed = np.flatnonzero(np.isfinite(ly))
    xs, ys = [], []
    for h in range(1, horizon + 1):
        o = observed[observed + h < len(ly)]
        o = o[np.isfinite(ly[o + h])]
        if len(o) == 0:
            continue
        xs.append(_ridge_rows(feats, o, np.full(len(o), h, dtype=float), horizon))
        ys.append(ly[o + h] - ly[o])
    X, y = np.vstack(xs), np.concatenate(ys)
    ok = np.isfinite(X).all(axis=1) & np.isfinite(y)
    X, y = X[ok], y[ok]
    mu, sd = X.mean(axis=0), X.std(axis=0)
    sd[sd == 0] = 1.0
    mu[0], sd[0] = 0.0, 1.0                                   # keep the intercept column as-is
    Z = (X - mu) / sd
    penalty = alpha * np.eye(Z.shape[1])
    penalty[0, 0] = 0.0                                       # do not shrink the intercept
    beta = np.linalg.solve(Z.T @ Z + penalty, Z.T @ y)

    origin = int(observed[-1])
    h = (future["ds"] - t["ds"].iloc[origin]).dt.days.to_numpy().astype(float)
    Xf = _ridge_rows(feats, np.full(len(h), origin), h, horizon)
    Xf = np.nan_to_num((Xf - mu) / sd)
    return np.exp(ly[origin] + Xf @ beta)


MODELS: dict[str, ModelFn] = {
    "naive_last": naive_last,
    "seasonal_naive_7": seasonal_naive_7,
    "prophet": prophet,
    "prophet_arrivals": prophet_arrivals,
    "ridge_direct": ridge_direct,
}


# ----------------------------------------------------------------------- metrics
def mape(y: np.ndarray, yhat: np.ndarray) -> float:
    y, yhat = np.asarray(y, float), np.asarray(yhat, float)
    mask = (y > 0) & np.isfinite(yhat)
    if not mask.any():
        return float("nan")
    return float(np.mean(np.abs(y[mask] - yhat[mask]) / y[mask]) * 100)


def mae(y: np.ndarray, yhat: np.ndarray) -> float:
    y, yhat = np.asarray(y, float), np.asarray(yhat, float)
    mask = np.isfinite(y) & np.isfinite(yhat)
    return float(np.mean(np.abs(y[mask] - yhat[mask]))) if mask.any() else float("nan")


def backtest_cutoffs(last_date: pd.Timestamp, horizon: int, folds: int) -> list[pd.Timestamp]:
    """Non-overlapping test windows ending at the last date: oldest cutoff first."""
    return [last_date - pd.Timedelta(days=horizon * k) for k in range(folds, 0, -1)]


# ---------------------------------------------------------------------- pipeline
def run_series(series: Series, models: list[str], horizon: int, folds: int, lag_days: int,
               run_id: str) -> tuple[pd.DataFrame, pd.DataFrame]:
    frame = series.frame
    use = [m for m in models if m != "prophet_arrivals" or series.has_arrivals]
    last = frame["ds"].max()
    bt_rows = []
    for fold, cutoff in enumerate(backtest_cutoffs(last, horizon, folds), start=1):
        train = frame[frame["ds"] <= cutoff]
        test = frame[(frame["ds"] > cutoff) & (frame["ds"] <= cutoff + pd.Timedelta(days=horizon))]
        fut = test[["ds", "arr_feat"]].reset_index(drop=True)
        for name in use:
            try:
                yhat = MODELS[name](train, fut)
            except Exception as err:  # one bad fit must not kill the run
                log.warning("%s %s fold %d failed: %s", series.market, name, fold, err)
                continue
            bt_rows.append(pd.DataFrame({
                "model": name, "fold": fold, "cutoff": cutoff, "ds": fut["ds"],
                "horizon_day": (fut["ds"] - cutoff).dt.days, "y": test["y"].to_numpy(), "yhat": yhat,
            }))
    bt = pd.concat(bt_rows, ignore_index=True) if bt_rows else pd.DataFrame()
    if bt.empty:
        return bt, pd.DataFrame()
    bt["ape"] = np.abs(bt["y"] - bt["yhat"]) / bt["y"]
    bt["pe"] = (bt["y"] - bt["yhat"]) / bt["yhat"]   # signed, relative to forecast, for intervals

    # final forecasts from the full history
    fut = future_frame(frame, horizon, lag_days)
    fc_rows = []
    for name in bt["model"].unique():
        try:
            yhat = MODELS[name](frame, fut)
        except Exception as err:
            log.warning("%s %s final fit failed: %s", series.market, name, err)
            continue
        pe = bt.loc[(bt["model"] == name) & bt["pe"].notna(), "pe"]
        lo_q, hi_q = (pe.quantile(0.10), pe.quantile(0.90)) if len(pe) >= 10 else (np.nan, np.nan)
        fc_rows.append(pd.DataFrame({
            "model": name, "ds": fut["ds"], "horizon_day": range(1, horizon + 1), "yhat": yhat,
            "yhat_lower": yhat * (1 + lo_q), "yhat_upper": yhat * (1 + hi_q),
        }))
    fc = pd.concat(fc_rows, ignore_index=True)
    for df in (bt, fc):
        df.insert(0, "market", series.market)
        df.insert(0, "state", series.state)
        df.insert(0, "commodity", series.commodity)
        df.insert(0, "run_id", run_id)
    return bt, fc


def summarise(bt: pd.DataFrame) -> pd.DataFrame:
    scored = bt.dropna(subset=["y"])
    metrics = (scored.groupby(["run_id", "commodity", "state", "market", "model"])
               .apply(lambda g: pd.Series({
                   "mape": mape(g["y"], g["yhat"]),
                   "mae": mae(g["y"], g["yhat"]),
                   "n_points": int(len(g)),
                   "n_folds": int(g["fold"].nunique()),
               }), include_groups=False)
               .reset_index())
    naive = metrics[metrics["model"] == "naive_last"][["commodity", "state", "market", "mape"]]
    naive = naive.rename(columns={"mape": "naive_mape"})
    metrics = metrics.merge(naive, on=["commodity", "state", "market"], how="left")
    metrics["improvement_vs_naive_pct"] = (1 - metrics["mape"] / metrics["naive_mape"]) * 100
    metrics["rank"] = metrics.groupby(["commodity", "state", "market"])["mape"].rank(method="first")
    metrics["is_best"] = metrics["rank"] == 1
    return metrics.drop(columns=["naive_mape"])


def run_forecast(settings: Settings, models: list[str] | None = None) -> dict[str, int]:
    cfg = settings.forecast
    horizon, folds = int(cfg["horizon_days"]), int(cfg["backtest_folds"])
    lag = int(cfg.get("arrivals_lag_days", horizon))
    if lag < horizon:
        raise ValueError("arrivals_lag_days must be >= horizon_days, otherwise future regressor values are unknown")
    models = models or list(cfg["models"])
    unknown = set(models) - set(MODELS)
    if unknown:
        raise ValueError(f"unknown models: {sorted(unknown)}")
    run_id = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S")

    with db.session(settings.database_path) as con:
        chosen = select_series(con, settings.commodities, int(cfg["markets_per_commodity"]),
                               int(cfg["min_history_days"]))
        log.info("forecasting %d series with %s", len(chosen), models)
        bts, fcs = [], []
        for row in chosen.itertuples(index=False):
            s = load_series(con, row.commodity, row.state, row.market, lag)
            bt, fc = run_series(s, models, horizon, folds, lag, run_id)
            if not bt.empty:
                bts.append(bt)
                fcs.append(fc)
                log.info("  %-7s %-22s done", row.commodity, row.market)
        if not bts:
            log.warning("no series has %s days of history yet: no forecasts this run",
                        cfg["min_history_days"])
            # never leave stale forecasts (e.g. from the demo) behind
            for name in ("forecast_backtest", "forecast_metrics", "forecasts"):
                con.execute(f"DROP TABLE IF EXISTS ml.{name}")
            return {"series": 0}
        bt = pd.concat(bts, ignore_index=True)
        fc = pd.concat(fcs, ignore_index=True)
        metrics = summarise(bt)
        best = metrics[metrics["is_best"]][["commodity", "state", "market", "model"]].assign(is_best=True)
        fc = fc.merge(best, on=["commodity", "state", "market", "model"], how="left")
        fc["is_best"] = fc["is_best"].fillna(False).astype(bool)
        fc["generated_at"] = datetime.now(timezone.utc).replace(tzinfo=None)

        con.execute("CREATE SCHEMA IF NOT EXISTS ml")
        for name, df in {"forecast_backtest": bt, "forecast_metrics": metrics, "forecasts": fc}.items():
            con.register("_df", df)
            con.execute(f"CREATE OR REPLACE TABLE ml.{name} AS SELECT * FROM _df")
            con.unregister("_df")
    return {"series": int(chosen.shape[0]), "forecast_rows": len(fc), "backtest_rows": len(bt)}
