"""DuckDB helpers: raw-layer schema and idempotent upserts."""

from __future__ import annotations

import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterator

import duckdb
import pandas as pd

PRICE_COLUMNS = [
    "source", "price_date", "state", "district", "market", "commodity",
    "variety", "grade", "min_price", "max_price", "modal_price",
]
PRICE_KEY = ["source", "price_date", "state", "district", "market", "commodity", "variety", "grade"]

ARRIVAL_COLUMNS = ["source", "arrival_date", "state", "district", "market", "commodity", "quantity_tonnes"]
ARRIVAL_KEY = ["source", "arrival_date", "state", "district", "market", "commodity"]

DDL = """
CREATE SCHEMA IF NOT EXISTS raw;

CREATE TABLE IF NOT EXISTS raw.prices (
    source        VARCHAR   NOT NULL,   -- 'ceda', 'datagovin' or 'sample'
    price_date    DATE      NOT NULL,
    state         VARCHAR   NOT NULL,
    district      VARCHAR   NOT NULL,
    market        VARCHAR   NOT NULL,
    commodity     VARCHAR   NOT NULL,
    variety       VARCHAR   NOT NULL,
    grade         VARCHAR   NOT NULL,
    min_price     DOUBLE,               -- Rs per quintal
    max_price     DOUBLE,
    modal_price   DOUBLE,
    loaded_at     TIMESTAMP NOT NULL,
    batch_id      VARCHAR   NOT NULL
);

CREATE TABLE IF NOT EXISTS raw.arrivals (
    source           VARCHAR   NOT NULL,
    arrival_date     DATE      NOT NULL,
    state            VARCHAR   NOT NULL,
    district         VARCHAR   NOT NULL,
    market           VARCHAR   NOT NULL,
    commodity        VARCHAR   NOT NULL,
    quantity_tonnes  DOUBLE,
    loaded_at        TIMESTAMP NOT NULL,
    batch_id         VARCHAR   NOT NULL
);

CREATE TABLE IF NOT EXISTS raw.ingestion_log (
    batch_id     VARCHAR,
    source       VARCHAR,
    target       VARCHAR,
    started_at   TIMESTAMP,
    finished_at  TIMESTAMP,
    rows_in      BIGINT,
    rows_written BIGINT,
    status       VARCHAR,
    message      VARCHAR
);
"""


def connect(db_path: Path | str, read_only: bool = False) -> duckdb.DuckDBPyConnection:
    db_path = Path(db_path)
    if not read_only:
        db_path.parent.mkdir(parents=True, exist_ok=True)
    return duckdb.connect(str(db_path), read_only=read_only)


@contextmanager
def session(db_path: Path | str, read_only: bool = False) -> Iterator[duckdb.DuckDBPyConnection]:
    con = connect(db_path, read_only=read_only)
    try:
        yield con
    finally:
        con.close()


def init_schema(con: duckdb.DuckDBPyConnection) -> None:
    con.execute(DDL)


def reset_raw(con: duckdb.DuckDBPyConnection) -> None:
    """Drop and recreate raw tables (used by `rebuild`, which reloads everything from the lake)."""
    con.execute("DROP TABLE IF EXISTS raw.prices; DROP TABLE IF EXISTS raw.arrivals;")
    init_schema(con)


def _clean_text(s: pd.Series) -> pd.Series:
    return s.fillna("").astype(str).str.strip()


def normalise_prices(df: pd.DataFrame) -> pd.DataFrame:
    """Coerce a price frame to the raw-layer contract (types, no NULL key parts)."""
    out = df.copy()
    for col in ["source", "state", "district", "market", "commodity", "variety", "grade"]:
        out[col] = _clean_text(out[col])
    out["price_date"] = pd.to_datetime(out["price_date"], errors="coerce").dt.date
    for col in ["min_price", "max_price", "modal_price"]:
        out[col] = pd.to_numeric(out[col], errors="coerce")
    out = out.dropna(subset=["price_date"])
    out = out[(out["market"] != "") & (out["commodity"] != "")]
    # Same key twice inside one batch: keep the last occurrence.
    out = out.drop_duplicates(subset=PRICE_KEY, keep="last")
    return out[PRICE_COLUMNS].reset_index(drop=True)


def normalise_arrivals(df: pd.DataFrame) -> pd.DataFrame:
    out = df.copy()
    for col in ["source", "state", "district", "market", "commodity"]:
        out[col] = _clean_text(out[col])
    out["arrival_date"] = pd.to_datetime(out["arrival_date"], errors="coerce").dt.date
    out["quantity_tonnes"] = pd.to_numeric(out["quantity_tonnes"], errors="coerce")
    out = out.dropna(subset=["arrival_date"])
    out = out[(out["market"] != "") & (out["commodity"] != "")]
    out = out.drop_duplicates(subset=ARRIVAL_KEY, keep="last")
    return out[ARRIVAL_COLUMNS].reset_index(drop=True)


def _upsert(con, table: str, df: pd.DataFrame, key: list[str], columns: list[str]) -> int:
    """Delete rows with the same natural key, then insert. Re-running a batch is a no-op."""
    if df.empty:
        return 0
    batch_id = uuid.uuid4().hex[:12]
    loaded_at = datetime.now(timezone.utc).replace(tzinfo=None)
    con.register("_batch", df)
    try:
        con.execute("BEGIN TRANSACTION")
        join = " AND ".join(f"t.{k} = b.{k}" for k in key)
        con.execute(f"DELETE FROM {table} AS t USING _batch AS b WHERE {join}")
        cols = ", ".join(columns)
        con.execute(
            f"INSERT INTO {table} ({cols}, loaded_at, batch_id) "
            f"SELECT {cols}, ?, ? FROM _batch",
            [loaded_at, batch_id],
        )
        con.execute("COMMIT")
    except Exception:
        con.execute("ROLLBACK")
        raise
    finally:
        con.unregister("_batch")
    return len(df)


def upsert_prices(con, df: pd.DataFrame) -> int:
    return _upsert(con, "raw.prices", normalise_prices(df), PRICE_KEY, PRICE_COLUMNS)


def upsert_arrivals(con, df: pd.DataFrame) -> int:
    return _upsert(con, "raw.arrivals", normalise_arrivals(df), ARRIVAL_KEY, ARRIVAL_COLUMNS)


def log_ingestion(con, *, source: str, target: str, started_at: datetime, rows_in: int,
                  rows_written: int, status: str, message: str = "") -> None:
    con.execute(
        "INSERT INTO raw.ingestion_log VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        [uuid.uuid4().hex[:12], source, target, started_at,
         datetime.now(timezone.utc).replace(tzinfo=None), rows_in, rows_written, status, message],
    )
