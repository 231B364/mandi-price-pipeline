"""Historical backfill from CEDA (Ashoka University) Agmarknet CSV exports.

CEDA publishes separate price and arrival files. Expected columns (extra columns are ignored):

    prices:   date, state_name, district_name, market_name, commodity_name,
              variety, grade, min_price, max_price, modal_price   (Rs per quintal)
    arrivals: date, state_name, district_name, market_name, commodity_name,
              quantity                                           (tonnes)

Common alternative column names (e.g. from Agmarknet portal exports) are mapped too.
The backfill:
  1. reads every CSV with DuckDB (fast, handles multi-GB files),
  2. keeps the configured commodities and dates >= backfill_start_date,
  3. picks the N busiest markets per commodity (most reporting days),
  4. writes filtered parquet to the lake and upserts into raw tables.
"""

from __future__ import annotations

import glob
import shutil
import logging
from datetime import datetime, timezone
from pathlib import Path

import duckdb
import pandas as pd

from . import db, lake
from .config import Settings

log = logging.getLogger(__name__)

ALIASES: dict[str, list[str]] = {
    "date": ["date", "price_date", "arrival_date", "reported_date", "report_date", "price date"],
    "state": ["state_name", "state"],
    "district": ["district_name", "district"],
    "market": ["market_name", "market", "market name"],
    "commodity": ["commodity_name", "commodity"],
    "variety": ["variety"],
    "grade": ["grade"],
    "min_price": ["min_price", "min price (rs./quintal)", "min_price_rs_quintal"],
    "max_price": ["max_price", "max price (rs./quintal)", "max_price_rs_quintal"],
    "modal_price": ["modal_price", "modal price (rs./quintal)", "modal_price_rs_quintal"],
    "quantity_tonnes": ["quantity", "quantity_tonnes", "arrivals_tonnes", "arrivals (tonnes)"],
}

PRICE_FIELDS = ["date", "state", "district", "market", "commodity", "variety", "grade",
                "min_price", "max_price", "modal_price"]
ARRIVAL_FIELDS = ["date", "state", "district", "market", "commodity", "quantity_tonnes"]
OPTIONAL = {"variety", "grade", "district"}


def _expand(pattern: str | Path) -> list[str]:
    p = Path(pattern)
    if p.is_dir():
        return sorted(str(x) for x in p.glob("*.csv"))
    return sorted(glob.glob(str(pattern)))


def _select_list(columns: list[str], fields: list[str]) -> str:
    lower = {c.lower().strip(): c for c in columns}
    parts = []
    for field in fields:
        match = next((lower[a] for a in ALIASES[field] if a in lower), None)
        if match is None:
            if field in OPTIONAL:
                parts.append(f"'' AS {field}")
                continue
            raise ValueError(f"Required column for '{field}' not found. Looked for {ALIASES[field]}; "
                             f"file has {columns}")
        parts.append(f'"{match}" AS {field}')
    return ", ".join(parts)


def read_csvs(files: list[str], fields: list[str], commodities: list[str], start_date: str) -> pd.DataFrame:
    """Read and filter CSVs with DuckDB, returning a frame with canonical column names."""
    con = duckdb.connect()
    frames = []
    wanted = [c.lower() for c in commodities]
    for f in files:
        rel = con.read_csv(f, all_varchar=True, header=True)
        select = _select_list(rel.columns, fields)
        q = f"""
            WITH src AS (SELECT {select} FROM read_csv(?, all_varchar = true, header = true))
            SELECT * FROM src
            WHERE lower(trim(commodity)) IN (SELECT unnest(?::VARCHAR[]))
              AND COALESCE(try_strptime(date, '%Y-%m-%d'), try_strptime(date, '%d/%m/%Y'),
                           try_strptime(date, '%d-%m-%Y'), try_strptime(date, '%d %b %Y'))
                  >= CAST(? AS DATE)
        """
        df = con.execute(q, [f, wanted, start_date]).df()
        log.info("read %s: %d matching rows", f, len(df))
        frames.append(df)
    con.close()
    if not frames:
        return pd.DataFrame(columns=fields)
    out = pd.concat(frames, ignore_index=True)
    out["date"] = _parse_dates(out["date"])
    # Canonicalise commodity spelling to the configured name (e.g. 'ONION' -> 'Onion').
    canon = {c.lower(): c for c in commodities}
    out["commodity"] = out["commodity"].str.strip().str.lower().map(canon)
    return out


def _parse_dates(s: pd.Series) -> pd.Series:
    parsed = pd.to_datetime(s, format="%Y-%m-%d", errors="coerce")
    for fmt in ("%d/%m/%Y", "%d-%m-%Y", "%d %b %Y"):
        missing = parsed.isna()
        if not missing.any():
            break
        parsed[missing] = pd.to_datetime(s[missing], format=fmt, errors="coerce")
    return parsed.dt.date


def pick_tracked_markets(prices: pd.DataFrame, n: int) -> pd.DataFrame:
    """Busiest N (state, market) per commodity, by number of distinct reporting days."""
    days = (prices.assign(state=prices["state"].str.strip(), market=prices["market"].str.strip())
            .groupby(["commodity", "state", "market"])["date"].nunique()
            .rename("reporting_days").reset_index())
    days = days.sort_values(["commodity", "reporting_days"], ascending=[True, False])
    return days.groupby("commodity").head(n).reset_index(drop=True)


def run_backfill(settings: Settings, prices_path: str | Path, arrivals_path: str | Path | None,
                 source: str = "ceda") -> dict[str, int]:
    started = datetime.now(timezone.utc).replace(tzinfo=None)
    price_files = _expand(prices_path)
    if not price_files:
        raise FileNotFoundError(f"No price CSVs found at {prices_path}")
    arrival_files = _expand(arrivals_path) if arrivals_path else []

    prices = read_csvs(price_files, PRICE_FIELDS, settings.commodities, settings.backfill_start_date)
    arrivals = (read_csvs(arrival_files, ARRIVAL_FIELDS, settings.commodities, settings.backfill_start_date)
                if arrival_files else pd.DataFrame(columns=ARRIVAL_FIELDS))

    tracked = pick_tracked_markets(prices, settings.markets_per_commodity)
    lake.write_tracked_markets(settings.lake_dir, tracked)
    prices = lake.filter_to_tracked(prices, tracked)
    arrivals = lake.filter_to_tracked(arrivals, tracked) if not arrivals.empty else arrivals

    prices = prices.rename(columns={"date": "price_date"}).assign(source=source)
    arrivals = arrivals.rename(columns={"date": "arrival_date"}).assign(source=source)
    prices_n = db.normalise_prices(prices)
    arrivals_n = db.normalise_arrivals(arrivals) if not arrivals.empty else arrivals

    lake.write_parquet(prices_n, settings.lake_dir / source / "prices.parquet")
    if not arrivals.empty:
        lake.write_parquet(arrivals_n, settings.lake_dir / source / "arrivals.parquet")

    sample_lake = settings.lake_dir / "sample"
    if source != "sample" and sample_lake.exists():
        # Real data has arrived: never let synthetic demo rows mix with it.
        shutil.rmtree(sample_lake)
        log.warning("removed demo sample data from the lake (%s)", sample_lake)

    with db.session(settings.database_path) as con:
        db.init_schema(con)
        if source != "sample":
            con.execute("DELETE FROM raw.prices WHERE source = 'sample'; "
                        "DELETE FROM raw.arrivals WHERE source = 'sample';")
        n_p = db.upsert_prices(con, prices_n)
        n_a = db.upsert_arrivals(con, arrivals_n) if not arrivals.empty else 0
        db.log_ingestion(con, source=source, target="raw.prices+arrivals", started_at=started,
                         rows_in=len(prices) + len(arrivals), rows_written=n_p + n_a, status="success",
                         message=f"{len(tracked)} tracked markets")
    log.info("backfill done: %d price rows, %d arrival rows, %d tracked markets", n_p, n_a, len(tracked))
    return {"prices": n_p, "arrivals": n_a, "tracked_markets": len(tracked)}
