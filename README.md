# 🧅 Mandi Price Pipeline & Forecaster

An automated data pipeline that collects **daily wholesale prices of onion, tomato and potato from Indian mandis**
(Agmarknet), cleans and models them with **dbt**, forecasts prices **14 days ahead**, and publishes everything
to a **Streamlit dashboard**. It runs every evening on **GitHub Actions** with no server to maintain.

> **Live dashboard:** _add your Streamlit Cloud link here_  ·  **Demo video:** _add link_

![Dashboard](docs/screenshots/dashboard_prices.png)
<sub>Screenshots in this README come from the synthetic demo dataset. Replace them after loading real data.</sub>

---

## Why this project

Onion and tomato prices make national news every year. Prices can double within weeks when supply drops. This
project asks three practical questions:

1. **Where are prices heading?** 14-day forecasts for the busiest mandis, with honest error ranges.
2. **Where is it cheapest right now?** The daily price spread across mandis for the same crop.
3. **Is something unusual happening?** Spike alerts, plus markets that stopped reporting.

It is built like a production pipeline rather than a notebook: scheduled ingestion, idempotent loads, tested
transformations, a model backtest and automated publishing.

## Architecture

```mermaid
flowchart LR
    A[CEDA Agmarknet CSVs<br/>history: prices + arrivals] -->|one-time backfill| L
    B[data.gov.in API<br/>today's prices] -->|daily 8 PM IST| L
    L[(Lake<br/>parquet in git)] -->|rebuild| R[(DuckDB raw)]
    R --> S[dbt staging] --> I[dbt intermediate<br/>clean · dedupe · flag] --> M[dbt marts]
    M --> F[Forecasting<br/>backtest + 5 models]
    M --> E[Serving parquet]
    F --> E
    E --> D[Streamlit dashboard]
```

| Layer | What happens | Tech |
|---|---|---|
| **Ingest** | CEDA history backfill (one time) and daily data.gov.in API pull, with retries and paging. Loads are idempotent (upsert on a natural key). | Python, requests, DuckDB |
| **Lake** | Filtered parquet snapshots committed to git are the source of truth. The database is disposable and rebuilt on every run, so GitHub Actions needs no external storage. | Parquet |
| **Transform** | Staging → intermediate → marts. Market-name standardisation, deduplication, rule-based and statistical rejection, all covered by tests. | dbt-duckdb |
| **Forecast** | Rolling-origin backtest of 5 models. The best model is picked per series. 80% intervals come from backtest errors. | Prophet, NumPy |
| **Serve** | Marts and forecasts exported to parquet. The dashboard reads only these files. | Streamlit, Plotly |
| **Orchestrate** | Daily scheduled workflow plus CI on every push (unit tests and a full run on sample data). | GitHub Actions |

## Data sources

| Source | Used for | Notes |
|---|---|---|
| [CEDA Agmarknet portal](https://agmarknet.ceda.ashoka.edu.in/) (Ashoka University) | Historical prices **and arrival quantities** | CSV download. Prices in ₹/quintal, arrivals in tonnes. |
| [data.gov.in](https://data.gov.in) Agmarknet API | Daily incremental prices | **Today's snapshot only** (not a history API), hence the daily schedule. Free API key. |

Only the configured commodities and the 25 busiest markets per commodity are kept (configurable). This keeps the
repo small and the forecasts meaningful.

## Data model (dbt)

| Model | Grain | Purpose |
|---|---|---|
| `stg_prices`, `stg_arrivals` | raw row | Typed, trimmed, normalised market key |
| `int_market_names` | market key | Canonical market name (`Lasalgaon(Niphad)` → `Lasalgaon`) from a seed file or the most common spelling |
| `int_prices_flagged` | raw row | Every row kept, with a `rejection_reason` (NULL = accepted) |
| `int_arrivals_cleaned` | date × market × commodity | Deduplicated arrivals |
| **`fct_daily_prices`** | date × market × commodity | Clean daily price (varieties combined) with arrivals joined |
| `dim_markets` | market | First/last report, coverage |
| `mart_mandi_spread` | date × commodity | Cheapest vs costliest mandi, spread % |
| `mart_price_spikes` | date × market × commodity | Price ≥ 30% above the market's trailing 7-day average |
| `mart_seasonality` | commodity × year × month | Seasonal index (month avg ÷ year avg, inflation-neutral) |
| `mart_market_reporting` | market × commodity | Gaps, coverage, stale-market flag |
| `mart_data_quality` | month × commodity × source × status | What was rejected and why |

### Data quality rules

Rows are **never silently dropped**. Each one gets a reason, and the first rule that matches wins:

| Rule | Catches |
|---|---|
| `duplicate` | Same date/market/variety from a lower-priority source or an older load |
| `missing_price` / `non_positive_price` | Empty or zero modal price |
| `inconsistent_range` | Not `min ≤ modal ≤ max` (typos in one field) |
| `outlier` | Modal price > 2.5× or < 1/2.5× the market's ±15-day rolling median (extra-zero typos on the whole row) |

**45 dbt tests** run on every build. They cover uniqueness of each mart's grain, `min ≤ modal ≤ max`, positive
prices, no future dates, referential integrity of spikes to facts, a warning if the rejection rate over the
last 30 days exceeds 10% (a sign of upstream format changes), and source freshness.

## Forecasting

**Backtest:** for each of the 15 busiest series (5 markets × 3 crops), the model is trained up to a cutoff and
predicts the next 14 days. This repeats over 4 non-overlapping windows and is scored with MAPE on days that
actually reported.

| Model | Idea |
|---|---|
| `naive_last` | Tomorrow's price = today's price (the baseline to beat) |
| `seasonal_naive_7` | Same weekday last week |
| `prophet` | Prophet on log price with yearly seasonality |
| `prophet_arrivals` | Prophet with an arrivals regressor, **lagged by the horizon** so its future values are already known (no leakage) |
| `ridge_direct` | Direct multi-horizon ridge regression on the **log price change** over h days. Inputs: momentum, distance from the 1-year norm, an arrivals anomaly signal and a seasonal shift. |

**Results on the synthetic demo data** (re-run on real data and update this table):

| Model | Avg MAPE | Median vs naive | Best in |
|---|---|---|---|
| **ridge_direct** | **7.44%** | **+11.6%** | **11 / 15 series** |
| naive_last | 8.38% | – | 4 / 15 |
| seasonal_naive_7 | 10.13% | −16.7% | 0 |
| prophet_arrivals | 15.19% | −87.8% | 0 |
| prophet | 15.83% | −95.3% | 0 |

**What it shows:** mandi prices behave close to a random walk over two weeks, so "same as today" is a strong
baseline. Prophet extrapolates trend and seasonality and lost badly. Modelling the *change* from today's price
starts from the naive answer and only adjusts it where momentum, mean reversion or supply signal justify it.
That model wins most clearly on tomato (the most volatile crop) and ties on potato (the most stable).

## Quick start

```bash
git clone <your-repo> && cd mandi-price-pipeline
python -m venv .venv && source .venv/bin/activate      # Windows: .venv\Scripts\activate
pip install -e ".[dashboard,dev]"

python -m mandi demo          # synthetic data → dbt build → forecast → export  (~1 min, no API key)
streamlit run dashboard/app.py
pytest -q                     # 18 unit tests
```

## Live mode: real data in one command

```bash
python -m mandi check-api     # is data.gov.in up, is the key valid, how fast?
python -m mandi go-live       # remove demo data → pull today's live prices → dbt build → export
streamlit run dashboard/app.py
```

`go-live` switches the project to the **live data.gov.in feed** and keeps every mandi that reports
onion, tomato or potato. The API only serves the current day, so history builds up by one day per run:

| History | What works |
|---|---|
| Day 1 | Latest prices table, cross-mandi spread, data-quality checks |
| ~4 days | Spike alerts (need 3 earlier reports per market) |
| A few months | Seasonality heatmap |
| 400 days | Forecasts (the Forecast tab shows a progress bar until then) |

To skip the wait, also load the CEDA history (below). It fills years of history at once, and forecasting
starts on the next run.

## Running on real data

1. **API key:** sign in at [data.gov.in](https://data.gov.in) → *My Account* → generate an API key.
   Copy `.env.example` to `.env` and paste it in.
2. **History:** download price and arrival CSVs for Onion, Tomato and Potato from the
   [CEDA Agmarknet portal](https://agmarknet.ceda.ashoka.edu.in/) into `data/backfill/prices/` and
   `data/backfill/arrivals/`, then run:
   ```bash
   python -m mandi backfill --prices data/backfill/prices --arrivals data/backfill/arrivals
   ```
   This removes the demo sample data automatically. Column names are mapped flexibly. If a file is rejected,
   the error lists the columns it expected and the columns it found.
3. **Daily refresh:** `python -m mandi daily` (rebuild → API ingest → dbt build → forecast → export).
4. **Automate it:** push to GitHub, add the repository secret `DATA_GOV_IN_API_KEY`
   (*Settings → Secrets and variables → Actions*). The `daily-pipeline` workflow then runs at 8 PM IST and
   commits refreshed data.
5. **Publish the dashboard:** on [Streamlit Community Cloud](https://streamlit.io/cloud), deploy
   `dashboard/app.py` from your repo. It redeploys whenever the daily job commits new data.

If data.gov.in changes the dataset, update `datagovin.resource_id` in `config/settings.yaml`.

## CLI

```
python -m mandi check-api   one small test request to data.gov.in
python -m mandi go-live     remove demo data and switch to the live feed
python -m mandi demo        end-to-end on synthetic data
python -m mandi backfill    load CEDA CSVs              (--prices, --arrivals, --source)
python -m mandi ingest      pull today's prices from data.gov.in
python -m mandi rebuild     recreate raw tables from the lake
python -m mandi transform   dbt seed + build            (--select)
python -m mandi forecast    backtest + forecast         (--models naive_last,ridge_direct)
python -m mandi export      write data/serving/*.parquet
python -m mandi daily       rebuild → ingest → transform → forecast → export
```

Everything tunable (commodities, markets kept, horizon, folds, spike threshold) lives in
[`config/settings.yaml`](config/settings.yaml).

## Project structure

```
├── config/settings.yaml        # all tunables
├── src/mandi/
│   ├── ingest_backfill.py      # CEDA CSV backfill (DuckDB reader, flexible column mapping)
│   ├── ingest_api.py           # data.gov.in client: paging, retries, idempotent snapshot
│   ├── lake.py                 # parquet lake + tracked markets
│   ├── db.py                   # raw schema, typed upserts, ingestion log
│   ├── forecast.py             # backtest, 5 models, empirical intervals
│   ├── export.py               # serving parquet + metadata.json
│   ├── sample_data.py          # realistic synthetic data (for demo/tests only)
│   └── cli.py
├── dbt/                        # staging → intermediate → marts, seeds, 45 tests
├── dashboard/app.py            # Streamlit: prices, forecast, spread, seasonality, alerts, data quality
├── tests/                      # pytest: parsing, retries, idempotency, backfill, models, metrics
├── data/lake/                  # committed source-of-truth snapshots
├── data/serving/               # committed dashboard data
└── .github/workflows/          # daily pipeline + CI
```

## Limitations and next steps

- The data.gov.in feed has no arrival quantities, so arrivals features update with each CEDA refresh (monthly).
- Forecast intervals are empirical from 4 backtest windows. More folds would give steadier ranges.
- Ideas: add more crops, weather (IMD rainfall) as a supply signal, and alerting by email or Telegram when a
  spike fires.

## Sample data disclaimer

`python -m mandi demo` uses **synthetic** data (`src/mandi/sample_data.py`). Market names are real mandis, but
every number is simulated, and the dashboard shows a banner while demo data is loaded. All results in this README
come from that demo run and should be replaced after loading real data.
