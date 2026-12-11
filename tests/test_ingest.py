from __future__ import annotations

from datetime import date

import pandas as pd
import pytest

from mandi import db, lake
from mandi.ingest_api import ApiError, fetch_commodity, parse_records, run_daily_ingest
from mandi.ingest_backfill import run_backfill
from mandi.sample_data import write_sample


class FakeResponse:
    def __init__(self, payload, status=200):
        self._payload, self.status_code, self.text = payload, status, str(payload)

    def json(self):
        return self._payload


def api_record(market="Lasalgaon", price="2000", day="11/12/2026", title_case=False):
    rec = {"state": "Maharashtra", "district": "Nashik", "market": market, "commodity": "Onion",
           "variety": "Red", "grade": "FAQ", "arrival_date": day,
           "min_price": "1800", "max_price": "2200", "modal_price": price}
    return {k.title(): v for k, v in rec.items()} if title_case else rec


# --------------------------------------------------------------------- parsing
@pytest.mark.parametrize("title_case", [False, True])
def test_parse_records_handles_both_field_styles(title_case):
    df = parse_records([api_record(title_case=title_case)])
    row = df.iloc[0]
    assert row["price_date"] == date(2026, 12, 11)
    assert row["modal_price"] == 2000
    assert row["market"] == "Lasalgaon"
    assert row["source"] == "datagovin"


def test_parse_records_turns_not_reported_into_null():
    df = parse_records([api_record(price="NR")])
    assert pd.isna(df.iloc[0]["modal_price"])


def test_fetch_pages_until_total_reached(settings):
    settings.raw["datagovin"]["page_size"] = 2
    pages = {0: [api_record("A"), api_record("B")], 2: [api_record("C")]}

    def fake_get(url, params, timeout):
        return FakeResponse({"total": 3, "records": pages[params["offset"]]})

    records = fetch_commodity(settings, "Onion", get=fake_get)
    assert [r["market"] for r in records] == ["A", "B", "C"]


def test_fetch_retries_then_gives_up(settings, monkeypatch):
    monkeypatch.setattr("mandi.ingest_api.time.sleep", lambda s: None)
    settings.raw["datagovin"]["max_retries"] = 2
    calls = []

    def failing_get(url, params, timeout):
        calls.append(1)
        return FakeResponse({}, status=503)

    with pytest.raises(ApiError):
        fetch_commodity(settings, "Onion", get=failing_get)
    assert len(calls) == 3


def test_missing_api_key_is_a_clear_error(settings):
    settings.api_key = None
    with pytest.raises(ApiError, match="DATA_GOV_IN_API_KEY"):
        fetch_commodity(settings, "Onion")


# ----------------------------------------------------------------- idempotency
def test_daily_ingest_is_idempotent(settings):
    def fake_get(url, params, timeout):
        return FakeResponse({"total": 1, "records": [api_record()] if params["filters[commodity]"] == "Onion" else []})

    run_daily_ingest(settings, date(2026, 12, 11), get=fake_get)
    run_daily_ingest(settings, date(2026, 12, 11), get=fake_get)
    with db.session(settings.database_path) as con:
        assert con.execute("select count(*) from raw.prices").fetchone()[0] == 1
    assert (settings.lake_dir / "datagovin" / "prices_2026-12-11.parquet").exists()


def test_upsert_replaces_corrected_values(settings):
    row = dict(source="ceda", price_date="2024-01-02", state="S", district="D", market="M",
               commodity="Onion", variety="Red", grade="FAQ", min_price=1, max_price=3, modal_price=2)
    with db.session(settings.database_path) as con:
        db.init_schema(con)
        db.upsert_prices(con, pd.DataFrame([row]))
        db.upsert_prices(con, pd.DataFrame([{**row, "modal_price": 2.5}]))
        assert con.execute("select count(*), max(modal_price) from raw.prices").fetchone() == (1, 2.5)


# --------------------------------------------------------------------- backfill
def test_backfill_from_sample_and_rebuild_from_lake(settings, tmp_path):
    prices, arrivals = write_sample(tmp_path / "sample", date(2023, 1, 1), date(2023, 6, 30))
    settings.raw["markets_per_commodity"] = 3
    out = run_backfill(settings, prices, arrivals, source="sample")
    assert out["tracked_markets"] == 9            # 3 commodities x 3 markets
    assert out["prices"] > 0 and out["arrivals"] > 0

    tracked = lake.read_tracked_markets(settings.lake_dir)
    assert set(tracked["commodity"]) == {"Onion", "Tomato", "Potato"}

    with db.session(settings.database_path) as con:
        before = con.execute("select count(*) from raw.prices").fetchone()[0]
        db.reset_raw(con)
        lake.load_lake_into_db(con, settings.lake_dir)
        after = con.execute("select count(*) from raw.prices").fetchone()[0]
    assert before == after


def test_backfill_rejects_files_missing_required_columns(settings, tmp_path):
    bad = tmp_path / "bad.csv"
    pd.DataFrame({"date": ["2024-01-01"], "commodity_name": ["Onion"]}).to_csv(bad, index=False)
    with pytest.raises(ValueError, match="Required column"):
        run_backfill(settings, bad, None)


def test_real_backfill_removes_demo_sample_data(settings, tmp_path):
    prices, arrivals = write_sample(tmp_path / "sample", date(2023, 1, 1), date(2023, 3, 31))
    run_backfill(settings, prices, arrivals, source="sample")
    assert (settings.lake_dir / "sample").exists()

    run_backfill(settings, prices, arrivals, source="ceda")   # stand-in for a real CEDA file
    assert not (settings.lake_dir / "sample").exists()
    with db.session(settings.database_path) as con:
        sources = {r[0] for r in con.execute("select distinct source from raw.prices").fetchall()}
    assert sources == {"ceda"}


def test_fetch_handles_server_capped_pages(settings):
    """Sample key returns 10 records even when limit=1000: paging must still reach the total."""
    data = [api_record(f"M{i}") for i in range(25)]

    def capped_get(url, params, timeout):
        o = params["offset"]
        return FakeResponse({"total": 25, "records": data[o:o + 10]})

    assert len(fetch_commodity(settings, "Onion", get=capped_get)) == 25


def test_timeout_shrinks_page_size_then_succeeds(settings, monkeypatch):
    import requests
    monkeypatch.setattr("mandi.ingest_api.time.sleep", lambda s: None)
    seen = []

    def slow_then_ok(url, params, timeout):
        seen.append(params["limit"])
        if params["limit"] > 50:
            raise requests.Timeout("read timed out")
        return FakeResponse({"total": 1, "records": [api_record()]})

    settings.raw["datagovin"]["page_size"] = 200
    assert len(fetch_commodity(settings, "Onion", get=slow_then_ok)) == 1
    assert seen == [200, 100, 50]


def test_check_api_reports_fields(settings):
    from mandi.ingest_api import check_api
    out = check_api(settings, get=lambda url, params, timeout: FakeResponse({"total": 99, "records": [api_record()]}))
    assert out["http_status"] == 200 and out["total_records_today"] == 99 and "modal_price" in out["fields"]


def test_go_live_removes_demo_data_and_demo_market_list(settings, tmp_path):
    from mandi.live import remove_demo_data
    prices, arrivals = write_sample(tmp_path / "sample", date(2023, 1, 1), date(2023, 2, 28))
    run_backfill(settings, prices, arrivals, source="sample")
    assert lake.read_tracked_markets(settings.lake_dir) is not None

    assert remove_demo_data(settings) is True
    assert not (settings.lake_dir / "sample").exists()
    assert lake.read_tracked_markets(settings.lake_dir) is None      # live feed keeps every market
    with db.session(settings.database_path) as con:
        assert con.execute("select count(*) from raw.prices").fetchone()[0] == 0
