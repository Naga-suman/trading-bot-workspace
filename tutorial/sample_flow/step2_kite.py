"""STEP 2 (kite-connect-analysis): live ticks become a candle; candles become indicators.

Real: the 1-minute candle builder and the scan behind GET /api/v1/analysis/scan-by-symbol.
Faked: the prices. They are made up here instead of coming from Zerodha.
"""

import json
import os
from datetime import datetime, timedelta
from pathlib import Path

import numpy as np

from app.core.schemas import Candle
from app.marketdata.bars import MinuteBarBuilder
from app.marketdata.calendar import IST
from app.services.analysis_service import AnalysisService

OUT = Path(os.environ["SAMPLE_OUT"])
TOKEN = 408065  # Kite's number for INFY on NSE
NOW = datetime(2026, 12, 14, 10, 0, tzinfo=IST)


def make_candles(stamps, start, end, wiggle, seed):
    """A gently rising, repeatable price path."""
    rng = np.random.default_rng(seed)
    closes = np.linspace(start, end, len(stamps)) + rng.normal(0, wiggle, len(stamps))
    closes[-1] = end
    opens = np.concatenate(([start], closes[:-1]))
    return [
        Candle(
            timestamp=t, open=round(float(o), 2), close=round(float(c), 2),
            high=round(float(max(o, c) + wiggle), 2), low=round(float(min(o, c) - wiggle), 2),
            volume=int(v),
        )
        for t, o, c, v in zip(stamps, opens, closes, rng.integers(80_000, 160_000, len(stamps)), strict=True)
    ]  # fmt: skip


def sessions(count):
    """The last `count` weekdays, ending today."""
    days, day = [], NOW.replace(hour=0, minute=0)
    while len(days) < count:
        if day.weekday() < 5:
            days.append(day)
        day -= timedelta(days=1)
    return days[::-1]


# 2a. ticks -> one 1-minute candle
ticks = [(5, 1509.0, 900_000), (20, 1511.5, 901_200), (41, 1508.4, 902_000), (58, 1510.2, 903_500)]
print("INPUT  ticks (second, price, total volume so far today):", ticks)
builder = MinuteBarBuilder()
for second, price, volume in ticks:
    builder.on_tick(TOKEN, NOW.replace(hour=9, minute=59, second=second), price, volume)
[bar] = builder.flush(NOW + timedelta(seconds=3))
print("OUTPUT candles_1m row:", json.dumps(bar.as_row("live"), default=str))

# 2b. candles -> indicators and patterns
quarter_hours = [d.replace(hour=9, minute=15) + timedelta(minutes=15 * i) for d in sessions(5) for i in range(25)]
intraday = make_candles([t for t in quarter_hours if t < NOW], 1468, 1510.2, 2.2, seed=7)
daily = make_candles(sessions(260), 1290, 1510.2, 9.0, seed=11)
service = AnalysisService()
result = {}
for name, candles in (("15minute", intraday), ("day", daily)):
    scan = service.scan(TOKEN, name, candles, tradingsymbol="INFY", exchange="NSE")
    result[name] = scan.model_dump(mode="json")
quote = {
    "last_price": 1510.2, "volume": 4_100_000,
    "ohlc": {"open": 1496.0, "high": 1513.0, "low": 1492.5, "close": 1488.0},
}  # fmt: skip
(OUT / "2_market.json").write_text(json.dumps({"quote": quote, "scans": result}, indent=1), encoding="utf-8")

shown = {k: v for k, v in result["15minute"].items() if k != "candles"}
shown["candlestick_patterns"] = shown["candlestick_patterns"][-2:]
print(f"\nINPUT  {len(intraday)} fifteen-minute candles + {len(daily)} daily candles of INFY")
print("OUTPUT scan (15minute, last 2 candlestick patterns):", json.dumps(shown, indent=2))
