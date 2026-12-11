# Interview notes: Mandi Price Pipeline

## 30-second pitch

> I built an automated pipeline for daily onion, tomato and potato prices from Indian mandis. It backfills
> years of history from CEDA, pulls new prices from the data.gov.in API every evening on GitHub Actions,
> cleans them in dbt with 45 data tests, and forecasts 14 days ahead. Prophet lost to a simple "same as today"
> baseline, so I built a model that predicts the *change* in price using arrivals and momentum. It beat the
> baseline by about X% MAPE. Everything is published to a Streamlit dashboard.

Replace X with your real-data number.

## Resume bullet (fill in real numbers)

> Built an automated pipeline ingesting daily mandi prices for **N** markets (Agmarknet / data.gov.in) with
> idempotent loads, dbt models and **45** data-quality tests; a direct price-change model using arrival volumes
> beat a naive baseline by **X%** MAPE in rolling backtests, published to a live Streamlit dashboard via
> scheduled GitHub Actions.

## Likely questions and how to answer

**Why DuckDB and not Postgres?**
The data is analytical and fits on one machine (thousands of rows a day). DuckDB is a file, needs no
server and is free in CI. The design keeps the DB disposable: the lake (parquet) is the source of truth, so
switching to Postgres only means changing the dbt profile.

**How do you make the loads idempotent?**
Every table has a natural key (source, date, state, district, market, commodity, variety, grade). The loader
deletes matching keys and inserts inside one transaction. Each daily API snapshot is also written to a file
named by date, so a re-run overwrites it instead of appending. There's a test that runs ingest twice and
checks the row count.

**What were the data-quality problems?**
Markets renamed over time (Lasalgaon → Lasalgaon(Niphad)), missing Sundays and holidays, multi-week reporting
gaps, extra-zero typos, zero prices, and min > modal. Each row gets a `rejection_reason` instead of being
dropped, so I can report what was removed and why (the `mart_data_quality` model and the dashboard tab).

**Why did Prophet do badly?**
Over two weeks, mandi prices behave close to a random walk: the best guess is roughly today's price. Prophet
fits a trend plus seasonality and extrapolates it, so after a supply shock it drifts away from the current
level. The ridge model predicts log(price in h days) − log(price today), so it starts from naive and only
adjusts with evidence.

**How did you avoid data leakage?**
(1) A rolling-origin backtest: train strictly before the cutoff, test after it. (2) The arrivals regressor is
lagged by the forecast horizon (14 days), so at forecast time every value it needs is already observed. (3) All
ridge features are computed from data up to the origin date only. (4) Rolling medians for outlier detection
apply only to cleaning, not to features.

**How are the prediction intervals computed?**
Empirically, from each model's own backtest errors: the 10th–90th percentile of percentage errors applied to
the forecast. That gives every model, including the naive one, a comparable 80% band without distributional
assumptions.

**What would you do with more time?**
Rainfall data as a supply signal, more folds for stabler intervals, alerting on spikes, and a hierarchical
model that shares information across markets for the same crop.

## Numbers to know (fill from your real run)

- Markets tracked: ___ · commodities: 3 · years of history: ___
- Rows ingested: ___ · % rejected: ___ (biggest reason: ___)
- Best model and MAPE: ___ · improvement over naive: ___
- Typical peak month (onion / tomato / potato): ___ / ___ / ___
