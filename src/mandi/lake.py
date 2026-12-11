"""The "lake": filtered parquet snapshots that are the pipeline's source of truth.

Layout (all under settings.lake_dir):

    <source>/prices.parquet            # historical backfill (source = ceda | sample)
    <source>/arrivals.parquet
    datagovin/prices_YYYY-MM-DD.parquet  # one snapshot per daily API run
    tracked_markets.csv                # (commodity, state, market) kept by the backfill

The DuckDB database is disposable: `mandi rebuild` recreates it from these files,
which is what the GitHub Actions job does on every run.
"""

from __future__ import annotations

from pathlib import Path

import duckdb
import pandas as pd

from . import db

TRACKED_MARKETS_FILE = "tracked_markets.csv"


def write_parquet(df: pd.DataFrame, path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    df.to_parquet(path, index=False)
    return path


def read_tracked_markets(lake_dir: Path) -> pd.DataFrame | None:
    path = lake_dir / TRACKED_MARKETS_FILE
    if not path.exists():
        return None
    return pd.read_csv(path, dtype=str).fillna("")


def write_tracked_markets(lake_dir: Path, df: pd.DataFrame) -> Path:
    path = lake_dir / TRACKED_MARKETS_FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    df.sort_values(["commodity", "state", "market"]).to_csv(path, index=False)
    return path


def filter_to_tracked(df: pd.DataFrame, tracked: pd.DataFrame | None) -> pd.DataFrame:
    """Keep rows whose (commodity, state, market) is tracked. Matching ignores case/whitespace."""
    if tracked is None or tracked.empty or df.empty:
        return df

    def key(frame: pd.DataFrame) -> pd.Series:
        return (frame["commodity"].str.strip().str.lower() + "|"
                + frame["state"].str.strip().str.lower() + "|"
                + frame["market"].str.strip().str.lower())

    wanted = set(key(tracked))
    return df[key(df).isin(wanted)].reset_index(drop=True)


def load_lake_into_db(con: duckdb.DuckDBPyConnection, lake_dir: Path) -> dict[str, int]:
    """Reload every lake file into the raw layer. Safe to run repeatedly."""
    counts = {"prices": 0, "arrivals": 0}
    if not lake_dir.exists():
        return counts
    for path in sorted(lake_dir.glob("*/prices*.parquet")):
        counts["prices"] += db.upsert_prices(con, pd.read_parquet(path))
    for path in sorted(lake_dir.glob("*/arrivals*.parquet")):
        counts["arrivals"] += db.upsert_arrivals(con, pd.read_parquet(path))
    return counts
