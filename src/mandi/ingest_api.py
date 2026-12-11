"""Daily incremental load from the data.gov.in Agmarknet API.

The API returns the *current* day's snapshot (it is not a history API), so the
job must run every day. Each run:
  1. pages through the API for every configured commodity (with retries/backoff),
  2. parses records (handles both lower-case and Title_Case field names),
  3. keeps only tracked markets (if a backfill has defined them),
  4. writes data/lake/datagovin/prices_<run-date>.parquet (overwritten on re-run -> idempotent),
  5. upserts into raw.prices.

Note: this feed has prices only. Arrival quantities come from the CEDA backfill.
"""

from __future__ import annotations

import logging
import time
from datetime import date, datetime, timezone
from typing import Any, Callable

import pandas as pd
import requests

from . import db, lake
from .config import Settings

log = logging.getLogger(__name__)

FIELD_MAP = {
    "state": "state",
    "district": "district",
    "market": "market",
    "commodity": "commodity",
    "variety": "variety",
    "grade": "grade",
    "arrival_date": "price_date",
    "min_price": "min_price",
    "max_price": "max_price",
    "modal_price": "modal_price",
}


# data.gov.in's public sample key: works for testing, but returns at most 10 records per request.
SAMPLE_KEY = "579b464db66ec23bdd000001cdd3946e44ce4aad7209ff7b23ac571b"


class ApiError(RuntimeError):
    pass


def parse_records(records: list[dict[str, Any]]) -> pd.DataFrame:
    """Turn raw API records into the raw-layer price shape."""
    rows = []
    for rec in records:
        lowered = {str(k).strip().lower(): v for k, v in rec.items()}
        row = {target: lowered.get(src) for src, target in FIELD_MAP.items()}
        rows.append(row)
    df = pd.DataFrame(rows, columns=list(FIELD_MAP.values()))
    if df.empty:
        return df.assign(source=pd.Series(dtype=str))
    # API dates look like '12/12/2026' (day first).
    df["price_date"] = pd.to_datetime(df["price_date"], format="%d/%m/%Y", errors="coerce").dt.date
    for col in ["min_price", "max_price", "modal_price"]:
        df[col] = pd.to_numeric(df[col].replace({"NR": None, "": None}), errors="coerce")
    df["source"] = "datagovin"
    return df


def fetch_commodity(settings: Settings, commodity: str,
                    get: Callable[..., requests.Response] | None = None) -> list[dict[str, Any]]:
    """Fetch every page for one commodity."""
    if not settings.api_key:
        raise ApiError("DATA_GOV_IN_API_KEY is not set. Get a free key at https://data.gov.in "
                       "(sign in -> My Account -> API key) and put it in .env or the GitHub secret.")
    get = get or requests.get
    if settings.api_key == SAMPLE_KEY:
        log.warning("using data.gov.in's public SAMPLE key (max 10 records per request, slow). "
                    "Generate your own key at data.gov.in -> My Account for the daily job.")
    cfg = settings.datagovin
    url = f"{cfg['base_url'].rstrip('/')}/{cfg['resource_id']}"
    params = {"api-key": settings.api_key, "format": "json",
              "limit": int(cfg.get("page_size", 200)), "filters[commodity]": commodity}
    offset, records = 0, []
    while True:
        params["offset"] = offset   # `limit` may shrink inside _get_with_retries after a timeout
        payload = _get_with_retries(get, url, params, cfg)
        page = payload.get("records", []) or []
        records.extend(page)
        total = int(payload.get("total", len(records)) or 0)
        # Advance by what the server actually returned: some keys (e.g. the public sample key)
        # are capped at 10 records per request regardless of `limit`.
        offset += len(page)
        log.info("%s: fetched %d/%d", commodity, len(records), total)
        if not page or offset >= total:
            break
    return records


def _get_with_retries(get, url: str, params: dict, cfg: dict) -> dict:
    """GET with exponential backoff. On a timeout the page size is halved (down to 50),
    because data.gov.in often times out on large pages but answers small ones."""
    retries = int(cfg.get("max_retries", 4))
    timeout = int(cfg.get("timeout_seconds", 90))
    last_err: Exception | None = None
    for attempt in range(retries + 1):
        try:
            resp = get(url, params=params, timeout=timeout)
            if resp.status_code == 429 or resp.status_code >= 500:
                raise ApiError(f"HTTP {resp.status_code}")
            if resp.status_code in (401, 403):
                raise ApiError(f"HTTP {resp.status_code}: API key rejected. Check DATA_GOV_IN_API_KEY.")
            if resp.status_code != 200:
                raise ApiError(f"HTTP {resp.status_code}: {resp.text[:200]}")
            payload = resp.json()
            if str(payload.get("status", "ok")).lower() == "error":
                raise ApiError(payload.get("message", "API returned status=error"))
            return payload
        except (requests.RequestException, ApiError, ValueError) as err:
            last_err = err
            if "key rejected" in str(err):
                raise
            if attempt == retries:
                break
            if isinstance(err, requests.Timeout) and int(params.get("limit", 0)) > 50:
                params["limit"] = max(50, int(params["limit"]) // 2)
                log.warning("timed out; retrying with smaller pages (limit=%s)", params["limit"])
            wait = 2 ** attempt
            log.warning("request failed (%s), retrying in %ss", err, wait)
            time.sleep(wait)
    raise ApiError(f"giving up after {retries + 1} attempts: {last_err}. data.gov.in may be slow or down; "
                   f"try `python -m mandi check-api`, or run again later.")


def check_api(settings: Settings, get: Callable[..., requests.Response] | None = None) -> dict[str, Any]:
    """One tiny request (5 rows) to see whether the API and key work, and how fast it answers."""
    if not settings.api_key:
        raise ApiError("DATA_GOV_IN_API_KEY is not set.")
    get = get or requests.get
    cfg = settings.datagovin
    url = f"{cfg['base_url'].rstrip('/')}/{cfg['resource_id']}"
    params = {"api-key": settings.api_key, "format": "json", "limit": 5, "offset": 0,
              "filters[commodity]": settings.commodities[0]}
    started = time.monotonic()
    resp = get(url, params=params, timeout=int(cfg.get("timeout_seconds", 90)))
    seconds = round(time.monotonic() - started, 1)
    out: dict[str, Any] = {"http_status": resp.status_code, "seconds": seconds}
    try:
        payload = resp.json()
        recs = payload.get("records", []) or []
        out.update({"total_records_today": payload.get("total"), "sample_rows": len(recs),
                    "fields": sorted(recs[0].keys()) if recs else [],
                    "first_row": recs[0] if recs else None, "message": payload.get("message")})
    except ValueError:
        out["body"] = resp.text[:300]
    return out


def run_daily_ingest(settings: Settings, run_date: date | None = None,
                     get: Callable[..., requests.Response] | None = None) -> dict[str, int]:
    started = datetime.now(timezone.utc).replace(tzinfo=None)
    run_date = run_date or date.today()
    frames = []
    for commodity in settings.commodities:
        frames.append(parse_records(fetch_commodity(settings, commodity, get=get)))
    df = pd.concat(frames, ignore_index=True) if frames else pd.DataFrame()
    rows_in = len(df)

    tracked = lake.read_tracked_markets(settings.lake_dir)
    df = lake.filter_to_tracked(df, tracked)
    df = db.normalise_prices(df) if not df.empty else df

    path = settings.lake_dir / "datagovin" / f"prices_{run_date.isoformat()}.parquet"
    if not df.empty:
        lake.write_parquet(df, path)

    with db.session(settings.database_path) as con:
        db.init_schema(con)
        written = db.upsert_prices(con, df) if not df.empty else 0
        status = "success" if written else "empty"
        db.log_ingestion(con, source="datagovin", target="raw.prices", started_at=started,
                         rows_in=rows_in, rows_written=written, status=status,
                         message=f"snapshot {path.name}")
    log.info("daily ingest: %d rows from API, %d kept and written", rows_in, written)
    return {"rows_in": rows_in, "rows_written": written}
