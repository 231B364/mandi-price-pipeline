"""Configuration loading: YAML settings plus environment variables."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

try:  # optional: load a local .env if python-dotenv is installed
    from dotenv import load_dotenv

    load_dotenv()
except ImportError:  # pragma: no cover
    pass

REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_SETTINGS = REPO_ROOT / "config" / "settings.yaml"


@dataclass
class Settings:
    raw: dict[str, Any]
    root: Path = REPO_ROOT
    api_key: str | None = field(default=None)

    # ---- paths -------------------------------------------------------------
    def _path(self, key: str, env: str) -> Path:
        value = os.environ.get(env) or self.raw["paths"][key]
        p = Path(value)
        return p if p.is_absolute() else self.root / p

    @property
    def database_path(self) -> Path:
        return self._path("database", "MANDI_DB_PATH")

    @property
    def lake_dir(self) -> Path:
        return self._path("lake", "MANDI_LAKE_DIR")

    @property
    def serving_dir(self) -> Path:
        return self._path("serving", "MANDI_SERVING_DIR")

    @property
    def dbt_dir(self) -> Path:
        return self.root / "dbt"

    # ---- domain ------------------------------------------------------------
    @property
    def commodities(self) -> list[str]:
        return list(self.raw["commodities"])

    @property
    def markets_per_commodity(self) -> int:
        return int(self.raw.get("markets_per_commodity", 25))

    @property
    def backfill_start_date(self) -> str:
        return str(self.raw.get("backfill_start_date", "2019-01-01"))

    @property
    def datagovin(self) -> dict[str, Any]:
        return dict(self.raw["datagovin"])

    @property
    def forecast(self) -> dict[str, Any]:
        return dict(self.raw["forecast"])

    @property
    def alerts(self) -> dict[str, Any]:
        return dict(self.raw["alerts"])


def load_settings(path: str | Path | None = None) -> Settings:
    settings_path = Path(path or os.environ.get("MANDI_SETTINGS", DEFAULT_SETTINGS))
    with open(settings_path, encoding="utf-8") as fh:
        raw = yaml.safe_load(fh)
    return Settings(raw=raw, api_key=os.environ.get("DATA_GOV_IN_API_KEY"))
