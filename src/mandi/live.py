"""`mandi go-live`: switch the project from demo data to the real data.gov.in feed.

Without a CEDA backfill there is no history yet, so:
  * demo sample data and the demo tracked-market list are removed,
  * every market reporting the configured commodities is kept (no tracked list),
  * history builds up one day per daily run; marts work from day 1, spikes after ~4 days,
    forecasts once a market has `forecast.min_history_days` of history.
Loading a CEDA backfill later is still supported and fills in the history instantly
(it then also creates a tracked-market list, which keeps the repo small).
"""

from __future__ import annotations

import logging
import shutil

from . import db, lake
from .config import Settings

log = logging.getLogger(__name__)


def remove_demo_data(settings: Settings) -> bool:
    """Delete sample data from the lake and database. Returns True if anything was removed."""
    removed = False
    sample_dir = settings.lake_dir / "sample"
    if sample_dir.exists():
        shutil.rmtree(sample_dir)
        removed = True
    has_real_backfill = any(settings.lake_dir.glob("ceda/prices*.parquet"))
    tracked = settings.lake_dir / lake.TRACKED_MARKETS_FILE
    if tracked.exists() and not has_real_backfill:
        tracked.unlink()          # that list came from the demo data; real market names differ
        removed = True
    if settings.database_path.exists():
        with db.session(settings.database_path) as con:
            db.init_schema(con)
            con.execute("DELETE FROM raw.prices WHERE source = 'sample'; "
                        "DELETE FROM raw.arrivals WHERE source = 'sample';")
    if removed:
        log.warning("removed demo sample data; the pipeline now uses real data only")
    return removed
