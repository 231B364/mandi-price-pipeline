"""Streamlit dashboard. Reads only the parquet files in data/serving/ (no database needed).

    streamlit run dashboard/app.py
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import duckdb
import pandas as pd
import plotly.express as px
import plotly.graph_objects as go
import streamlit as st

SERVING = Path(os.environ.get("MANDI_SERVING_DIR") or Path(__file__).resolve().parents[1] / "data" / "serving")
MODEL_LABELS = {
    "naive_last": "Naive (last price)",
    "seasonal_naive_7": "Seasonal naive (7 days)",
    "prophet": "Prophet",
    "prophet_arrivals": "Prophet + arrivals",
    "ridge_direct": "Ridge (price change model)",
}
MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]

st.set_page_config(page_title="Mandi Price Monitor", page_icon="🧅", layout="wide")


# ------------------------------------------------------------------ data access
@st.cache_resource
def connection() -> duckdb.DuckDBPyConnection:
    con = duckdb.connect()
    for f in SERVING.glob("*.parquet"):
        con.execute(f"CREATE VIEW {f.stem} AS SELECT * FROM read_parquet('{f.as_posix()}')")
    return con


@st.cache_data(ttl=3600)
def q(sql: str, params: tuple = ()) -> pd.DataFrame:
    return connection().execute(sql, list(params)).df()


def table_exists(name: str) -> bool:
    return (SERVING / f"{name}.parquet").exists()


if not table_exists("fct_daily_prices"):
    st.error("No data found in data/serving/. Run `python -m mandi demo` (sample data) "
             "or `python -m mandi daily` first.")
    st.stop()

meta = json.loads((SERVING / "metadata.json").read_text()) if (SERVING / "metadata.json").exists() else {}

# ------------------------------------------------------------------ header
st.title("🧅 Mandi Price Monitor")
st.caption("Wholesale prices for onion, tomato and potato across major Indian mandis (Rs per quintal). "
           "Source: Agmarknet via data.gov.in and CEDA, Ashoka University.")
history_days = int(meta.get("max_history_days", 0) or 0)
needed_days = int(meta.get("min_history_days_for_forecast", 400) or 400)
if not meta.get("is_demo_data"):
    st.success(f"**Live data** from data.gov.in · latest prices: **{meta.get('as_of_date')}** · "
               f"history collected: **{history_days} day{'s' if history_days != 1 else ''}**", icon="🟢")
if meta.get("is_demo_data"):
    st.warning("**Demo mode:** this dashboard is showing synthetic sample data generated for development, "
               "not real market prices. Run the backfill with real CEDA files to replace it.", icon="⚠️")

# ------------------------------------------------------------------ sidebar
commodities = q("select distinct commodity from fct_daily_prices order by 1")["commodity"].tolist()
commodity = st.sidebar.selectbox("Commodity", commodities)
markets_df = q("""select market || ', ' || state as label, market, state, count(*) as n
                  from fct_daily_prices where commodity = ? group by all order by n desc""", (commodity,))
default_markets = markets_df["label"].head(4).tolist()
chosen = st.sidebar.multiselect("Markets", markets_df["label"].tolist(), default=default_markets)
max_date = q("select max(price_date) d from fct_daily_prices")["d"].iloc[0]
window = st.sidebar.select_slider("Period", options=["3M", "6M", "1Y", "2Y", "5Y", "All"], value="1Y")
days = {"3M": 90, "6M": 182, "1Y": 365, "2Y": 730, "5Y": 1826, "All": 100_000}[window]
start_date = pd.Timestamp(max_date) - pd.Timedelta(days=days)
st.sidebar.divider()
st.sidebar.caption(f"Data as of **{meta.get('as_of_date', max_date)}**  \n"
                   f"Last refresh: {meta.get('generated_at', 'n/a')}  \n"
                   f"Sources: {', '.join(meta.get('sources', []))}")

sel = markets_df[markets_df["label"].isin(chosen)]
sel_pairs = list(zip(sel["state"], sel["market"]))

# ------------------------------------------------------------------ KPIs
kpi = q("""
    with latest as (
        select market, state, modal_price, price_date,
               row_number() over (partition by state, market order by price_date desc) rn
        from fct_daily_prices where commodity = ? and price_date > ?::date - interval 14 days
    ),
    week_ago as (
        select median(modal_price) p from fct_daily_prices
        where commodity = ? and price_date between ?::date - interval 10 days and ?::date - interval 7 days
    )
    select median(modal_price) as median_now, count(*) as markets,
           (select p from week_ago) as median_week_ago
    from latest where rn = 1
""", (commodity, max_date, commodity, max_date, max_date))
spikes_7d = q("select count(*) n from mart_price_spikes where commodity = ? and price_date > ?::date - interval 7 days",
              (commodity, max_date))["n"].iloc[0]
spread = q("select spread_pct, cheapest_market, costliest_market from mart_mandi_spread "
           "where commodity = ? order by price_date desc limit 1", (commodity,))

c1, c2, c3, c4 = st.columns(4)
now, wk = kpi["median_now"].iloc[0], kpi["median_week_ago"].iloc[0]
c1.metric("Median modal price", f"₹{now:,.0f}/qtl",
          f"{(now / wk - 1) * 100:+.1f}% vs last week" if pd.notna(wk) and wk else None, delta_color="inverse")
c2.metric("Markets reporting (14 days)", int(kpi["markets"].iloc[0]))
c3.metric("Price spikes (7 days)", int(spikes_7d))
if not spread.empty:
    c4.metric("Cross-mandi spread today", f"{spread['spread_pct'].iloc[0]:.0f}%",
              help=f"Cheapest: {spread['cheapest_market'].iloc[0]} · Costliest: {spread['costliest_market'].iloc[0]}")

tabs = st.tabs(["📈 Prices", "🔮 Forecast", "↔️ Mandi spread", "🗓️ Seasonality", "🚨 Alerts", "🧹 Data quality"])

# ------------------------------------------------------------------ prices
with tabs[0]:
    latest = q("""
        select market, state, district, min_price, modal_price, max_price, price_date
        from fct_daily_prices
        where commodity = ? and price_date = (select max(price_date) from fct_daily_prices where commodity = ?)
        order by modal_price desc""", (commodity, commodity))
    if not latest.empty:
        st.subheader(f"Latest {commodity.lower()} prices · {latest['price_date'].iloc[0]:%d %b %Y}")
        st.caption(f"{len(latest)} mandis reported. ₹ per quintal (100 kg).")
        st.dataframe(latest.drop(columns="price_date"), hide_index=True, width="stretch", height=280,
                     column_config={"market": "Mandi", "state": "State", "district": "District",
                                    "min_price": st.column_config.NumberColumn("Min ₹/qtl", format="₹%d"),
                                    "modal_price": st.column_config.NumberColumn("Modal ₹/qtl", format="₹%d"),
                                    "max_price": st.column_config.NumberColumn("Max ₹/qtl", format="₹%d")})
    if not sel_pairs:
        st.info("Pick at least one market in the sidebar.")
    else:
        df = q("""select price_date, market || ', ' || state as market, modal_price, arrivals_tonnes
                  from fct_daily_prices
                  where commodity = ? and price_date >= ? and (market || ', ' || state) in (select unnest(?::VARCHAR[]))
                  order by price_date""", (commodity, start_date, chosen))
        smooth = st.toggle("Smooth (7-day average)", value=True)
        if smooth:
            df["modal_price"] = df.groupby("market")["modal_price"].transform(lambda s: s.rolling(7, min_periods=1).mean())
        few_days = df["price_date"].nunique() < 30
        fig = px.line(df, x="price_date", y="modal_price", color="market", markers=few_days,
                      labels={"modal_price": "Modal price (₹/qtl)", "price_date": "", "market": ""})
        fig.update_layout(height=430, legend=dict(orientation="h", y=-0.15), margin=dict(t=10))
        st.plotly_chart(fig, width="stretch")

        if df["arrivals_tonnes"].notna().any():
            st.subheader("Prices vs arrivals")
            st.caption("When less produce reaches the mandi, prices usually rise. Weekly totals, first selected market.")
            first = df[df["market"] == chosen[0]].set_index("price_date")
            wk = first.resample("W").agg({"modal_price": "mean", "arrivals_tonnes": "sum"}).reset_index()
            fig2 = go.Figure()
            fig2.add_bar(x=wk["price_date"], y=wk["arrivals_tonnes"], name="Arrivals (tonnes/week)",
                         marker_color="#c7d2fe", yaxis="y2")
            fig2.add_scatter(x=wk["price_date"], y=wk["modal_price"], name="Modal price (₹/qtl)",
                             line=dict(color="#4338ca", width=2.5))
            fig2.update_layout(height=360, margin=dict(t=10), legend=dict(orientation="h", y=-0.2),
                               yaxis=dict(title="₹/qtl"), yaxis2=dict(title="tonnes", overlaying="y", side="right",
                                                                     showgrid=False))
            st.plotly_chart(fig2, width="stretch")

# ------------------------------------------------------------------ forecast
with tabs[1]:
    if not table_exists("forecasts"):
        st.info(f"**Forecasts start once markets have {needed_days} days of price history.** "
                f"The busiest market has {history_days} so far. The daily job adds one day each run, "
                f"or load the CEDA history (see README) to start forecasting immediately.")
        st.progress(min(history_days / needed_days, 1.0), text=f"{history_days} / {needed_days} days")
    else:
        fc_markets = q("select distinct market || ', ' || state as label from forecasts where commodity = ? order by 1",
                       (commodity,))["label"].tolist()
        if not fc_markets:
            st.info("No forecasts for this commodity.")
        else:
            label = st.selectbox("Market", fc_markets)
            metrics = q("""select model, mape, mae, improvement_vs_naive_pct, is_best, n_points
                           from forecast_metrics where commodity = ? and market || ', ' || state = ?
                           order by mape""", (commodity, label))
            models = metrics["model"].tolist()
            best = metrics.loc[metrics["is_best"], "model"].iloc[0]
            model = st.radio("Model", models, index=models.index(best), horizontal=True,
                             format_func=lambda m: MODEL_LABELS.get(m, m) + (" ★" if m == best else ""))
            hist = q("""select price_date, modal_price from fct_daily_prices
                        where commodity = ? and market || ', ' || state = ? and price_date > ?::date - interval 120 days
                        order by 1""", (commodity, label, max_date))
            fc = q("""select ds, yhat, yhat_lower, yhat_upper from forecasts
                      where commodity = ? and market || ', ' || state = ? and model = ? order by ds""",
                   (commodity, label, model))
            fig = go.Figure()
            fig.add_scatter(x=hist["price_date"], y=hist["modal_price"], name="Actual", mode="lines",
                            line=dict(color="#334155"))
            if fc["yhat_upper"].notna().any():
                fig.add_scatter(x=pd.concat([fc["ds"], fc["ds"][::-1]]),
                                y=pd.concat([fc["yhat_upper"], fc["yhat_lower"][::-1]]),
                                fill="toself", fillcolor="rgba(79,70,229,0.15)", line=dict(width=0),
                                name="80% range (from backtest errors)", hoverinfo="skip")
            fig.add_scatter(x=fc["ds"], y=fc["yhat"], name="Forecast", mode="lines+markers",
                            line=dict(color="#4f46e5", width=2.5))
            fig.update_layout(height=420, margin=dict(t=10), legend=dict(orientation="h", y=-0.15),
                              yaxis_title="₹/qtl")
            st.plotly_chart(fig, width="stretch")

            st.subheader("How good is each model? (backtest)")
            st.caption("Each model was trained on data up to a cutoff and asked to predict the next 14 days, "
                       "repeated over several cutoffs. MAPE = average % error. Lower is better.")
            show = metrics.assign(Model=metrics["model"].map(lambda m: MODEL_LABELS.get(m, m)))
            st.dataframe(
                show[["Model", "mape", "mae", "improvement_vs_naive_pct", "n_points"]].rename(columns={
                    "mape": "MAPE %", "mae": "MAE ₹/qtl", "improvement_vs_naive_pct": "vs naive %",
                    "n_points": "Days scored"}),
                hide_index=True, width="stretch",
                column_config={"MAPE %": st.column_config.NumberColumn(format="%.2f"),
                               "MAE ₹/qtl": st.column_config.NumberColumn(format="%.0f"),
                               "vs naive %": st.column_config.NumberColumn(format="%+.1f")})

            overall = q("""select model, avg(mape) as mape, sum(is_best::int) as wins, count(*) as series
                           from forecast_metrics group by 1 order by 2""")
            overall["model"] = overall["model"].map(lambda m: MODEL_LABELS.get(m, m))
            fig3 = px.bar(overall, x="mape", y="model", orientation="h", text=overall["wins"].map(lambda w: f"best in {w}"),
                          labels={"mape": "Average MAPE % across all forecast series", "model": ""})
            fig3.update_layout(height=280, margin=dict(t=30), yaxis=dict(autorange="reversed"),
                               title="All markets and commodities")
            st.plotly_chart(fig3, width="stretch")

# ------------------------------------------------------------------ spread
with tabs[2]:
    sp = q("""select price_date, spread_pct, median_modal_price, cheapest_market, costliest_market, n_markets
              from mart_mandi_spread where commodity = ? and price_date >= ? order by price_date""",
           (commodity, start_date))
    st.caption("Spread = how much more the costliest mandi charged than the cheapest one on the same day. "
               "Wide spreads point to transport/storage frictions or arbitrage opportunities.")
    sp["spread_7d"] = sp["spread_pct"].rolling(7, min_periods=1).mean()
    fig = px.area(sp, x="price_date", y="spread_7d", labels={"spread_7d": "Spread % (7-day avg)", "price_date": ""})
    fig.update_layout(height=340, margin=dict(t=10))
    st.plotly_chart(fig, width="stretch")
    cheap = q("""select cheapest_market as market, count(*) as days_cheapest from mart_mandi_spread
                 where commodity = ? and price_date >= ? group by 1 order by 2 desc limit 5""", (commodity, start_date))
    dear = q("""select costliest_market as market, count(*) as days_costliest from mart_mandi_spread
                where commodity = ? and price_date >= ? group by 1 order by 2 desc limit 5""", (commodity, start_date))
    a, b = st.columns(2)
    a.markdown("**Most often the cheapest**")
    a.dataframe(cheap, hide_index=True, width="stretch")
    b.markdown("**Most often the costliest**")
    b.dataframe(dear, hide_index=True, width="stretch")

# ------------------------------------------------------------------ seasonality
with tabs[3]:
    se = q("select year, month, seasonal_index from mart_seasonality where commodity = ? order by 1, 2", (commodity,))
    if se["month"].nunique() < 3:
        st.info("Seasonality needs at least a few months of data. It fills in as the daily job collects history, "
                "or immediately after loading the CEDA history.")
    else:
        pivot = se.pivot(index="year", columns="month", values="seasonal_index").reindex(columns=range(1, 13))
        pivot.columns = MONTHS
        st.caption("Each cell = that month's average price ÷ that year's average. 1.20 means 20% above the year's norm. "
                   "Comparing within a year removes inflation, so months line up across years.")
        fig = px.imshow(pivot, color_continuous_scale="RdYlGn_r", zmin=0.6, zmax=1.4, aspect="auto",
                        text_auto=".2f", labels=dict(color="Index"))
        fig.update_layout(height=60 + 34 * len(pivot), margin=dict(t=10))
        fig.update_yaxes(tickmode="linear", dtick=1, title=None)
        st.plotly_chart(fig, width="stretch")
        typical = se.groupby("month")["seasonal_index"].mean()
        peak, low = typical.idxmax(), typical.idxmin()
        st.info(f"**{commodity}** is typically most expensive in **{MONTHS[peak - 1]}** "
                f"({(typical[peak] - 1) * 100:+.0f}% vs the year's average) and cheapest in **{MONTHS[low - 1]}** "
                f"({(typical[low] - 1) * 100:+.0f}%).")

# ------------------------------------------------------------------ alerts
with tabs[4]:
    st.caption("A spike is a day when a market's modal price was well above its own trailing 7-day average "
               "(threshold set in config/settings.yaml). Needs at least 3 earlier reports per market.")
    spikes = q("""select price_date, market, state, modal_price, trailing_7d_avg, pct_above_trailing, arrivals_tonnes
                  from mart_price_spikes where commodity = ? and price_date >= ? order by price_date desc""",
               (commodity, start_date))
    st.dataframe(spikes, hide_index=True, width="stretch",
                 column_config={"pct_above_trailing": st.column_config.ProgressColumn(
                     "% above 7-day avg", format="%.0f%%", min_value=0, max_value=100)})
    st.subheader("Markets that went quiet")
    stale = q("""select market, state, last_report_date, days_since_last_report, longest_gap_days, coverage_ratio
                 from mart_market_reporting where commodity = ? and is_stale order by days_since_last_report desc""",
              (commodity,))
    if stale.empty:
        st.success("Every tracked market has reported recently.")
    else:
        st.dataframe(stale, hide_index=True, width="stretch")

# ------------------------------------------------------------------ data quality
with tabs[5]:
    dq = q("""select report_month, status, sum(n_rows) as n_rows from mart_data_quality
              where commodity = ? group by 1, 2 order by 1""", (commodity,))
    tot = dq.groupby("status")["n_rows"].sum().astype(int).sort_values(ascending=False)
    rejected = int(tot.drop("accepted", errors="ignore").sum())
    st.caption("Every raw row is checked by the dbt cleaning layer; rejected rows are kept with a reason, never silently dropped.")
    a, b = st.columns([1, 2])
    a.metric("Rows checked", f"{int(tot.sum()):,}")
    a.metric("Rejected", f"{rejected:,}", f"{rejected / tot.sum() * 100:.2f}% of rows", delta_color="off")
    a.dataframe(tot.rename("rows").reset_index(), hide_index=True, width="stretch")
    fig = px.bar(dq[dq["status"] != "accepted"], x="report_month", y="n_rows", color="status",
                 labels={"n_rows": "Rejected rows", "report_month": ""})
    fig.update_layout(height=340, margin=dict(t=10), legend=dict(orientation="h", y=-0.2))
    b.plotly_chart(fig, width="stretch")
    st.subheader("Market reporting coverage")
    cov = q("""select market, state, reporting_days, coverage_ratio, longest_gap_days, gaps_over_week
               from mart_market_reporting where commodity = ? order by coverage_ratio""", (commodity,))
    st.dataframe(cov, hide_index=True, width="stretch",
                 column_config={"coverage_ratio": st.column_config.ProgressColumn("Coverage", format="%.2f",
                                                                                   min_value=0, max_value=1)})
