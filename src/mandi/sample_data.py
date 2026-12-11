"""Synthetic CEDA-format data for local development, tests and demos.

THIS IS NOT REAL MARKET DATA. Market names are real mandis so the dashboard looks
familiar, but every number is simulated. Rows loaded from it carry source='sample'
and the dashboard shows a "demo data" banner while any sample rows are present.

The generator deliberately reproduces the problems found in real Agmarknet data,
so the cleaning layer and the dbt tests have something to catch:
  * markets renamed over time ("Lasalgaon" -> "Lasalgaon(Niphad)")
  * Sundays/holidays and random days missing, plus a multi-week reporting gap
  * typos: prices x10, zero prices, min_price > modal_price
  * several varieties for one market/day, and exact duplicate rows
Prices react to arrivals with a lag, so an arrivals-aware forecast has real signal.
"""

from __future__ import annotations

from datetime import date, timedelta
from pathlib import Path

import numpy as np
import pandas as pd

# commodity -> (base price Rs/quintal, month of seasonal price peak, arrivals elasticity)
COMMODITIES = {
    "Onion": (1800.0, 10, 0.55),
    "Tomato": (1500.0, 7, 0.65),
    "Potato": (1200.0, 11, 0.35),
}

# (state, district, market name over time, price multiplier, base arrivals tonnes)
MARKETS = {
    "Onion": [
        ("Maharashtra", "Nashik", [("2000-01-01", "Lasalgaon"), ("2022-04-01", "Lasalgaon(Niphad)")], 0.92, 900),
        ("Maharashtra", "Nashik", [("2000-01-01", "Pimpalgaon")], 0.95, 600),
        ("Maharashtra", "Pune", [("2000-01-01", "Pune")], 1.02, 700),
        ("NCT of Delhi", "Delhi", [("2000-01-01", "Azadpur")], 1.12, 800),
        ("Karnataka", "Bangalore", [("2000-01-01", "Bangalore")], 1.05, 500),
        ("Madhya Pradesh", "Indore", [("2000-01-01", "Indore")], 0.98, 450),
        ("Gujarat", "Bhavnagar", [("2000-01-01", "Mahuva(Station Road)")], 0.90, 350),
        ("West Bengal", "Kolkata", [("2000-01-01", "Bara Bazar (Posta Bazar)")], 1.10, 300),
    ],
    "Tomato": [
        ("Andhra Pradesh", "Chittor", [("2000-01-01", "Madanapalli")], 0.88, 700),
        ("Karnataka", "Kolar", [("2000-01-01", "Kolar")], 0.90, 650),
        ("NCT of Delhi", "Delhi", [("2000-01-01", "Azadpur")], 1.15, 600),
        ("Maharashtra", "Pune", [("2000-01-01", "Pune")], 1.03, 400),
        ("Maharashtra", "Nashik", [("2000-01-01", "Nashik")], 0.97, 350),
        ("Karnataka", "Bangalore", [("2000-01-01", "Bangalore"), ("2021-01-01", "BANGALORE APMC")], 1.00, 450),
        ("Uttar Pradesh", "Lucknow", [("2000-01-01", "Lucknow")], 1.08, 250),
    ],
    "Potato": [
        ("Uttar Pradesh", "Agra", [("2000-01-01", "Agra")], 0.92, 900),
        ("Uttar Pradesh", "Farukhabad", [("2000-01-01", "Farukhabad")], 0.90, 700),
        ("NCT of Delhi", "Delhi", [("2000-01-01", "Azadpur")], 1.10, 650),
        ("West Bengal", "Hooghly", [("2000-01-01", "Sheoraphuly")], 0.95, 500),
        ("Gujarat", "Banaskanth", [("2000-01-01", "Deesa")], 0.93, 450),
        ("Punjab", "Jalandhar", [("2000-01-01", "Jalandhar City")], 0.97, 300),
        ("Madhya Pradesh", "Indore", [("2000-01-01", "Indore")], 1.00, 350),
    ],
}

VARIETIES = {"Onion": ["Red", "Local"], "Tomato": ["Hybrid", "Local"], "Potato": ["Jyoti", "Local"]}

CEDA_PRICE_COLS = ["date", "state_name", "state_id", "district_name", "district_id", "market_name",
                   "market_id", "census_state_name", "census_state_id", "census_district_name",
                   "census_district_id", "commodity_name", "commodity_id", "variety", "grade",
                   "min_price", "max_price", "modal_price"]
CEDA_ARRIVAL_COLS = CEDA_PRICE_COLS[:13] + ["quantity"]


def _name_on(history: list[tuple[str, str]], d: date) -> str:
    name = history[0][1]
    for start, n in history:
        if d >= date.fromisoformat(start):
            name = n
    return name


def generate(start: date, end: date, seed: int = 42) -> tuple[pd.DataFrame, pd.DataFrame]:
    rng = np.random.default_rng(seed)
    days = pd.date_range(start, end, freq="D")
    doy = days.dayofyear.to_numpy()
    price_rows, arrival_rows = [], []

    for c_id, (commodity, (base, peak_month, elasticity)) in enumerate(COMMODITIES.items(), start=1):
        peak_doy = (peak_month - 1) * 30.4 + 15
        season = np.cos(2 * np.pi * (doy - peak_doy) / 365.25)          # +1 at price peak
        # national supply shock shared by all markets of a commodity (AR(1) in log space)
        # plus occasional supply-shock jumps (monsoon damage, export bans...) that decay over weeks
        jump_prob = {"Tomato": 0.006, "Onion": 0.004, "Potato": 0.002}[commodity]
        shock = np.zeros(len(days))
        for t in range(1, len(days)):
            jump = rng.normal(0.35, 0.10) if rng.random() < jump_prob else 0.0
            shock[t] = 0.985 * shock[t - 1] + rng.normal(0, 0.035) + jump
        trend = np.linspace(0, np.log(1.45), len(days))                 # ~45% nominal rise over the period

        for m_id, (state, district, history, mult, base_arr) in enumerate(MARKETS[commodity], start=1):
            # arrivals: low when prices peak, plus noise and the shared shock (supply drives price)
            log_arr = (np.log(base_arr) - 0.45 * season - 0.8 * shock
                       + rng.normal(0, 0.18, len(days)))
            arrivals = np.exp(log_arr)
            arr_roll = pd.Series(log_arr).rolling(10, min_periods=1).mean().shift(7).bfill().to_numpy()
            local = np.zeros(len(days))
            for t in range(1, len(days)):
                local[t] = 0.9 * local[t - 1] + rng.normal(0, 0.03)
            log_price = (np.log(base * mult) + trend + 0.18 * season + 0.6 * shock
                         - elasticity * (arr_roll - np.log(base_arr)) + local)
            modal = np.exp(log_price)

            gap_start = rng.integers(min(200, len(days) // 3), max(len(days) - 60, len(days) // 3 + 1))  # one multi-week gap
            for t, d in enumerate(days):
                dd = d.date()
                if d.dayofweek == 6 and rng.random() < 0.9:             # most Sundays closed
                    continue
                if rng.random() < 0.06 or gap_start <= t < gap_start + 24:
                    continue
                market = _name_on(history, dd)
                ids = [state, c_id * 100 + m_id, district, m_id, market, c_id * 1000 + m_id,
                       state, c_id * 100 + m_id, district, m_id, commodity, c_id]
                n_var = 2 if rng.random() < 0.25 else 1
                for v in range(n_var):
                    p = modal[t] * (1 + (0.06 if v else 0)) * rng.normal(1, 0.015)
                    lo, hi = p * rng.uniform(0.80, 0.93), p * rng.uniform(1.06, 1.20)
                    r = rng.random()
                    if r < 0.0015:
                        p, lo, hi = p * 10, lo * 10, hi * 10             # extra zero on the whole row
                    elif r < 0.003:
                        p *= 10                                          # extra zero on modal only
                    elif r < 0.005:
                        p, lo, hi = 0.0, 0.0, 0.0                        # zero price
                    elif r < 0.008:
                        lo = p * 1.1                                     # min > modal
                    price_rows.append([dd.isoformat(), *ids, VARIETIES[commodity][v], "FAQ",
                                       round(lo), round(hi), round(p)])
                if rng.random() < 0.92:
                    arrival_rows.append([dd.isoformat(), *ids, round(float(arrivals[t]), 1)])

    prices = pd.DataFrame(price_rows, columns=CEDA_PRICE_COLS)
    prices = pd.concat([prices, prices.sample(frac=0.004, random_state=seed)], ignore_index=True)  # duplicates
    arrivals = pd.DataFrame(arrival_rows, columns=CEDA_ARRIVAL_COLS)
    return prices, arrivals


def write_sample(out_dir: Path, start: date, end: date | None = None, seed: int = 42) -> tuple[Path, Path]:
    end = end or (date.today() - timedelta(days=1))
    prices, arrivals = generate(start, end, seed)
    (out_dir / "prices").mkdir(parents=True, exist_ok=True)
    (out_dir / "arrivals").mkdir(parents=True, exist_ok=True)
    p = out_dir / "prices" / "sample_prices.csv"
    a = out_dir / "arrivals" / "sample_arrivals.csv"
    prices.to_csv(p, index=False)
    arrivals.to_csv(a, index=False)
    return p, a
