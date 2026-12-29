"""STEP 3 (analysis-service): the candles become the analysis that the AI service decides on.

Real: the calculator registry, parameter validation, the executor and every calculator the AI
service asks for (the lists are read from ai-trade-decision-service/app/gateways/analysis.py).
Simplified: candles come from step 2's file instead of the PostgreSQL candle store, with made-up
older ones in front because the checklist needs 250 bars. The calls for the index, the futures and
the whole market are left out: they need candles of other instruments.
"""

import ast
import asyncio
import json
import math
import os
from datetime import timedelta
from pathlib import Path

import numpy as np
import pandas as pd

from app.calculators.registry import get_registry
from app.engine.analyze import SCAN_CALCULATORS
from app.engine.executor import CalculatorExecutor

OUT = Path(os.environ["SAMPLE_OUT"])
CLIENT = Path(__file__).parents[2] / "ai-trade-decision-service/app/gateways/analysis.py"


def calls_of_the_ai_service() -> dict[str, list]:
    """SIGNALS_15M and SIGNALS_DAY, without importing the other service's code."""
    names, values = ("_TREND", "SIGNALS_15M", "SIGNALS_DAY"), {}
    for node in ast.parse(CLIENT.read_text(encoding="utf-8")).body:
        if isinstance(node, ast.Assign) and node.targets[0].id in names:
            exec(compile(ast.Module([node], []), str(CLIENT), "exec"), values)
    return {k: [(c["id"], c.get("params", {})) for c in values[k]] for k in names[1:]}


def frame_of(scan: dict, older: int = 0, step: timedelta = timedelta()) -> pd.DataFrame:
    """Step 2's candles, with ``older`` calmly rising made-up ones before them."""
    frame = pd.DataFrame(scan["candles"])
    frame.index = pd.to_datetime(frame.pop("timestamp"))
    if not older:
        return frame.assign(oi=float("nan"))
    first, rng = float(frame["open"].iloc[0]), np.random.default_rng(3)
    wiggle = float((frame["high"] - frame["low"]).mean()) / 3
    close = np.linspace(first * 0.96, first, older) + rng.normal(0, wiggle, older)
    start = np.r_[close[0], close[:-1]]
    before = pd.DataFrame(
        {"open": start, "high": np.maximum(start, close) + wiggle, "low": np.minimum(start, close) - wiggle,
         "close": close, "volume": rng.integers(80_000, 160_000, older)},
        index=[frame.index[0] - step * (older - i) for i in range(older)],
    )  # fmt: skip
    return pd.concat([before, frame]).assign(oi=float("nan"))


def same(a, b) -> bool:
    if isinstance(a, dict) and isinstance(b, dict):
        return a.keys() == b.keys() and all(same(a[k], b[k]) for k in a)
    if isinstance(a, int | float) and isinstance(b, int | float):
        return math.isclose(a, b, rel_tol=1e-9, abs_tol=1e-9)
    return a == b


async def main() -> None:
    scans = json.loads((OUT / "2_market.json").read_text(encoding="utf-8"))["scans"]
    get_registry("")
    calls = calls_of_the_ai_service()
    executor = CalculatorExecutor(0, "")

    async def run(wanted, frame) -> dict:
        return {r["id"]: r for r in await executor.run(wanted, frame)}

    async def scan(name: str) -> dict:
        """GET /analysis/scan-by-symbol: the same answer the gateway's old route gave."""
        found = await run([(c, {}) for c in SCAN_CALCULATORS], frame_of(scans[name]))
        return {**scans[name], "indicators": found["indicators"]["output"]}

    async def signals(name: str, wanted, step: timedelta) -> dict:
        """POST /analyze."""
        return {"interval": name, "results": await run(wanted, frame_of(scans[name], 400, step))}

    try:
        names = ("scan_15m", "scan_day", "signals_15m", "signals_day")
        answers = await asyncio.gather(
            scan("15minute"), scan("day"),
            signals("15minute", calls["SIGNALS_15M"], timedelta(minutes=15)), signals("day", calls["SIGNALS_DAY"], timedelta(days=1)),
        )  # fmt: skip
    finally:
        executor.shutdown()
    result = dict(zip(names, answers, strict=True))
    (OUT / "3_analysis.json").write_text(json.dumps(result, default=str), encoding="utf-8")

    print("INPUT  four calls at the same time, as the AI service sends them:", ", ".join(names))
    for name in names[2:]:
        done = result[name]["results"]
        failed = [k for k, r in done.items() if r.get("error")]
        print(f"OUTPUT {name}: {len(done)} calculators, failed: {failed or 'none'}")
        print("       checklist votes:", json.dumps(done["technical_checklist"]["output"]["votes"]))
        print("       supertrend:", json.dumps({k: done["supertrend"]["output"][k] for k in ("value", "direction")}))
    equal = same(result["scan_15m"]["indicators"], scans["15minute"]["indicators"])
    print("\nSame indicators as the gateway in step 2:", equal)


asyncio.run(main())
