from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from mandi.config import Settings, load_settings


@pytest.fixture()
def settings(tmp_path: Path, monkeypatch) -> Settings:
    """Settings pointing every path at a temporary directory."""
    monkeypatch.setenv("MANDI_DB_PATH", str(tmp_path / "test.duckdb"))
    monkeypatch.setenv("MANDI_LAKE_DIR", str(tmp_path / "lake"))
    monkeypatch.setenv("MANDI_SERVING_DIR", str(tmp_path / "serving"))
    monkeypatch.setenv("DATA_GOV_IN_API_KEY", "test-key")
    s = load_settings()
    s.raw = yaml.safe_load(yaml.safe_dump(s.raw))  # copy
    s.raw["backfill_start_date"] = "2023-01-01"
    return s
