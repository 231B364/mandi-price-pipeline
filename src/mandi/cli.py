"""Command line entry point:  python -m mandi <command>

Commands
  go-live      remove demo data, pull live prices, build everything (needs DATA_GOV_IN_API_KEY)
  demo         generate sample data, then transform -> forecast -> export (no API key needed)
  backfill     load CEDA price/arrival CSVs into the lake and the database
  ingest       pull today's prices from the data.gov.in API
  check-api    one small test request: is the API up, is the key valid, how fast?
  rebuild      recreate the database's raw layer from the lake parquet files
  transform    dbt seed + build (models and data tests)
  forecast     backtest and forecast prices
  export       write marts and forecasts to data/serving/ for the dashboard
  daily        rebuild -> ingest -> transform -> forecast -> export (what CI runs)
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import subprocess
import sys
from datetime import date

from . import db, lake
from .config import Settings, load_settings

log = logging.getLogger("mandi")


def cmd_rebuild(s: Settings, _args) -> None:
    with db.session(s.database_path) as con:
        db.reset_raw(con)
        counts = lake.load_lake_into_db(con, s.lake_dir)
    log.info("rebuilt raw layer from lake: %s", counts)


def cmd_backfill(s: Settings, args) -> None:
    from .ingest_backfill import run_backfill

    print(json.dumps(run_backfill(s, args.prices, args.arrivals, source=args.source)))


def cmd_ingest(s: Settings, args) -> None:
    from .ingest_api import run_daily_ingest

    run_date = date.fromisoformat(args.date) if args.date else None
    print(json.dumps(run_daily_ingest(s, run_date)))


def cmd_check_api(s: Settings, _args) -> None:
    from .ingest_api import check_api

    print(json.dumps(check_api(s), indent=2, default=str))


def cmd_transform(s: Settings, args) -> None:
    env = {**os.environ, "MANDI_DB_PATH": str(s.database_path)}
    dbt_vars = json.dumps({
        "spike_pct_threshold": s.alerts.get("spike_pct_threshold", 30),
        "stale_market_days": s.alerts.get("stale_market_days", 7),
    })
    cmd = ["dbt", "build", "--project-dir", str(s.dbt_dir), "--profiles-dir", str(s.dbt_dir),
           "--vars", dbt_vars]
    if args.select:
        cmd += ["--select", args.select]
    log.info("running: %s", " ".join(cmd))
    result = subprocess.run(cmd, env=env, cwd=s.root)
    if result.returncode != 0:
        sys.exit(f"dbt build failed (exit {result.returncode})")


def cmd_forecast(s: Settings, args) -> None:
    from .forecast import run_forecast

    models = args.models.split(",") if args.models else None
    print(json.dumps(run_forecast(s, models)))


def cmd_export(s: Settings, _args) -> None:
    from .export import run_export

    print(json.dumps(run_export(s)))


def cmd_go_live(s: Settings, args) -> None:
    from .live import remove_demo_data

    remove_demo_data(s)
    cmd_rebuild(s, args)
    cmd_ingest(s, argparse.Namespace(date=None))
    cmd_transform(s, argparse.Namespace(select=None))
    cmd_forecast(s, argparse.Namespace(models=None))
    cmd_export(s, args)
    log.info("live mode on. Run `python -m mandi daily` once a day (GitHub Actions does it for you) "
             "to build history; forecasts start once markets have %s days of it.",
             s.forecast["min_history_days"])


def cmd_demo(s: Settings, args) -> None:
    from .ingest_backfill import run_backfill
    from .sample_data import write_sample

    sample_dir = s.root / "data" / "sample"
    log.info("generating synthetic sample data (NOT real prices) in %s", sample_dir)
    prices, arrivals = write_sample(sample_dir, date.fromisoformat(s.backfill_start_date))
    with db.session(s.database_path) as con:
        db.reset_raw(con)
    run_backfill(s, prices, arrivals, source="sample")
    cmd_transform(s, argparse.Namespace(select=None))
    cmd_forecast(s, argparse.Namespace(models=args.models))
    cmd_export(s, args)


def cmd_daily(s: Settings, args) -> None:
    cmd_rebuild(s, args)
    if s.api_key:
        cmd_ingest(s, argparse.Namespace(date=None))
    else:
        log.warning("DATA_GOV_IN_API_KEY not set: skipping API ingest, using lake data only")
    cmd_transform(s, argparse.Namespace(select=None))
    cmd_forecast(s, argparse.Namespace(models=None))
    cmd_export(s, args)


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="mandi", description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--settings", help="path to settings.yaml")
    p.add_argument("-v", "--verbose", action="store_true")
    sub = p.add_subparsers(dest="command", required=True)

    b = sub.add_parser("backfill", help="load CEDA CSVs")
    b.add_argument("--prices", required=True, help="price CSV file, folder or glob")
    b.add_argument("--arrivals", help="arrival CSV file, folder or glob")
    b.add_argument("--source", default="ceda", choices=["ceda", "sample"])
    b.set_defaults(func=cmd_backfill)

    i = sub.add_parser("ingest", help="pull today's prices from data.gov.in")
    i.add_argument("--date", help="run date used to name the snapshot (default: today)")
    i.set_defaults(func=cmd_ingest)

    t = sub.add_parser("transform", help="dbt seed + build")
    t.add_argument("--select", help="dbt selector")
    t.set_defaults(func=cmd_transform)

    f = sub.add_parser("forecast", help="backtest + forecast")
    f.add_argument("--models", help="comma-separated subset, e.g. naive_last,prophet")
    f.set_defaults(func=cmd_forecast)

    d = sub.add_parser("demo", help="end-to-end run on synthetic data")
    d.add_argument("--models", help="comma-separated subset (default: all from settings)")
    d.set_defaults(func=cmd_demo)

    for name, fn, help_ in [("check-api", cmd_check_api, "one small test request to data.gov.in"),
                            ("go-live", cmd_go_live, "remove demo data and switch to the live data.gov.in feed"),
                            ("rebuild", cmd_rebuild, "reload raw layer from the lake"),
                            ("export", cmd_export, "write serving parquet"),
                            ("daily", cmd_daily, "full daily run (CI)")]:
        sub.add_parser(name, help=help_).set_defaults(func=fn)
    return p


def main(argv: list[str] | None = None) -> None:
    args = build_parser().parse_args(argv)
    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO,
                        format="%(asctime)s %(levelname)-7s %(name)s: %(message)s", datefmt="%H:%M:%S")
    settings = load_settings(args.settings)
    args.func(settings, args)


if __name__ == "__main__":
    main()
