"""Export marts and forecast tables to parquet for the dashboard (data/serving/)."""

from __future__ import annotations

import json
from datetime import datetime, timezone

from . import db
from .config import Settings

TABLES = [
    "marts.fct_daily_prices",
    "marts.dim_markets",
    "marts.mart_market_reporting",
    "marts.mart_mandi_spread",
    "marts.mart_price_spikes",
    "marts.mart_seasonality",
    "marts.mart_data_quality",
    "ml.forecasts",
    "ml.forecast_metrics",
    "ml.forecast_backtest",
]


def run_export(settings: Settings) -> dict[str, int]:
    out_dir = settings.serving_dir
    out_dir.mkdir(parents=True, exist_ok=True)
    counts: dict[str, int] = {}
    with db.session(settings.database_path, read_only=True) as con:
        existing = {f"{s}.{t}" for s, t in con.execute(
            "select table_schema, table_name from information_schema.tables").fetchall()}
        for table in TABLES:
            name = table.split(".")[1]
            path = out_dir / f"{name}.parquet"
            if table not in existing:
                path.unlink(missing_ok=True)   # e.g. old demo forecasts
                continue
            con.execute(f"COPY (SELECT * FROM {table}) TO '{path.as_posix()}' (FORMAT parquet, COMPRESSION zstd)")
            counts[name] = con.execute(f"SELECT count(*) FROM {table}").fetchone()[0]
        sources = [r[0] for r in con.execute(
            "select distinct source from raw.prices order by 1").fetchall()]
        as_of = con.execute("select max(price_date) from marts.fct_daily_prices").fetchone()[0]
        history_days = con.execute(
            "select coalesce(max(n), 0) from (select count(distinct price_date) n from marts.fct_daily_prices "
            "group by state, market, commodity)").fetchone()[0]
        last_ingest = con.execute(
            "select max(finished_at) from raw.ingestion_log where status = 'success'").fetchone()[0]
    meta = {
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "as_of_date": as_of.isoformat() if as_of else None,
        "last_successful_ingest": last_ingest.isoformat() if last_ingest else None,
        "sources": sources,
        "is_demo_data": "sample" in sources,
        "max_history_days": int(history_days),
        "min_history_days_for_forecast": int(settings.forecast["min_history_days"]),
        "commodities": settings.commodities,
        "row_counts": counts,
    }
    (out_dir / "metadata.json").write_text(json.dumps(meta, indent=2))
    return counts
