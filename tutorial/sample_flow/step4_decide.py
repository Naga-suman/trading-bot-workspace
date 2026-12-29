"""STEP 4 (ai-trade-decision-service): the alert becomes a paper trade, and later an exit.

Real: Redis stream listener, intake, evaluator, analysis digest, prompt, vote parsing, consensus, risk rules, paper
execution, exit manager, charges and the journal.
Faked: Redis (in memory), the database (a temporary SQLite file), the clock, the prices and the three
AI models, whose replies are written below. DRY_RUN is on and the fake broker refuses every order.
"""

import asyncio
import json
import logging
import os
import tempfile
from datetime import UTC, datetime, timedelta
from pathlib import Path

import fakeredis.aioredis
from sqlalchemy import select

from app.ai.base import ProviderSpec
from app.ai.registry import AIPanel
from app.config import Settings
from app.container import build_container
from app.db import create_engine
from app.gateways.analysis import ENTRY_CALLS, StockAnalysis
from app.market_calendar import Clock, MarketCalendar
from app.models import Alert, AlertTicker, Base, Decision, Position, TradeJournal

OUT = Path(os.environ["SAMPLE_OUT"])
ALERT = json.loads((OUT / "1_alert.json").read_text(encoding="utf-8"))
ANALYSIS = json.loads((OUT / "3_analysis.json").read_text(encoding="utf-8"))
MARKET = json.loads((OUT / "2_market.json").read_text(encoding="utf-8"))


def buy(confidence, stop, target, why):
    return {
        "news_valid": True, "news_relevant_to_symbol": True, "already_priced_in": False, "action": "BUY",
        "product": "INTRADAY", "confidence": confidence, "entry_price": 1510.2, "stop_loss": stop,
        "target": target, "time_horizon_minutes": 90, "reasoning": why,
    }  # fmt: skip


SKIP = {"news_valid": True, "action": "NO_TRADE", "confidence": 0.6, "reasoning": "Part of the move may be priced in"}
GOOD = [
    json.dumps(buy(0.80, 1502.0, 1526.0, "Profit beat and price above VWAP")),
    "Here is my answer:\n```json\n" + json.dumps(buy(74, 1503.0, 1524.0, "Strong results, uptrend intact")) + "\n```",
    json.dumps(SKIP),
]
POOR_REWARD = [json.dumps(buy(0.8, 1502.0, 1514.0, "Small upside"))] * 2 + [json.dumps(SKIP)]


class ScriptedAI:
    """Stands in for OpenRouter/Groq/Gemini: returns raw text, which the real AIPanel parses."""

    spec = ProviderSpec("sample", "openai", "none", "", ["model-a", "model-b", "model-c"])
    replies = GOOD

    async def list_models(self):
        return []

    async def complete(self, model, system, user):
        self.last_prompt = user
        return self.replies[self.spec.models.index(model)]

    async def aclose(self):
        pass


class SampleBroker:
    """Stands in for the HTTP client of kite-connect-analysis; serves step 2's quote."""

    ltp = MARKET["quote"]["last_price"]

    async def quote(self, symbol):
        return {**MARKET["quote"], "last_price": self.ltp}

    async def margins(self):
        return {"net": 100_000.0}

    async def place_order(self, order):
        raise AssertionError("a sample run must never place an order")

    async def order_charges(self, orders):
        from app.gateways.kite import GatewayError

        raise GatewayError("offline sample: use the rate card in the settings")


class SampleAnalysis:
    """Stands in for the HTTP client of analysis-service; serves step 3's output."""

    async def analyze_stock(self, symbol, now, calls=ENTRY_CALLS, required=(), limit=None):
        have = {name: ANALYSIS[name] for name in calls if name in ANALYSIS}
        return StockAnalysis(have, {name: "not in the sample" for name in calls if name not in have})


def show(title, obj):
    print(f"\n{title}:", json.dumps(obj, indent=2, default=str))


async def run(folder: Path) -> None:
    settings = Settings(
        _env_file=None, database_url=f"sqlite+aiosqlite:///{(folder / 'sample.db').as_posix()}", dry_run=True,
        openrouter_api_key="", groq_api_key="", gemini_api_key="", stream_block_ms=10,
    )  # fmt: skip
    now = [datetime(2026, 12, 14, 4, 30, tzinfo=UTC)]  # Monday 10:00 IST
    engine = create_engine(settings)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    ai, broker = ScriptedAI(), SampleBroker()
    redis = fakeredis.aioredis.FakeRedis(decode_responses=True)
    c = build_container(
        settings, clock=Clock(lambda: now[0]), broker=broker, analysis=SampleAnalysis(), panel=AIPanel([ai]), engine=engine, redis=redis,
        calendar=MarketCalendar(settings, holidays=set()),
    )  # fmt: skip

    async def deliver(alert):
        """XADD like news-signals does, then read it with the real consumer-group listener."""
        await redis.xadd(settings.alert_stream, {"payload": json.dumps(alert)})
        await c.listener.ensure_group()
        entries = await redis.xreadgroup(c.listener.group, c.listener.consumer, {c.listener.stream: ">"}, count=10)
        await c.listener._process(entries)

    async def latest(model):
        async with c.sessionmaker() as s:
            return await s.scalar(select(model).order_by(model.id.desc()).limit(1))

    try:
        # 4a. a good idea becomes a paper trade
        await deliver(ALERT)
        waiting = await latest(AlertTicker)
        if waiting is None:
            raise SystemExit("The alert names no stock, so there is nothing to evaluate.")
        print("4a. INPUT  alert from step 1:", ALERT["title"])
        print(f"    stored: {waiting.symbol} is {waiting.status}")
        await c.evaluator.dispatch()
        decision, pos, alert = await latest(Decision), await latest(Position), await latest(Alert)
        (OUT / "4_prompt.txt").write_text(ai.last_prompt, encoding="utf-8")
        view = decision.market_context["analysis"]["intraday_15m"]
        show("    ANALYSIS the AI models see (part)", {k: view[k] for k in ("signals_up", "signals_down", "up_share")})
        consensus = {k: v for k, v in decision.consensus.items() if k not in ("reasoning", "entry_price")}
        show("    CONSENSUS of 3 AI replies", consensus)
        if not decision.risk_result:
            raise SystemExit(f"\n    No trade: {alert.outcome_summary}")
        print("\n    RISK CHECKS:")
        for r in decision.risk_result["checks"]:
            print(f"      {'PASS' if r['passed'] else 'FAIL'}  {r['rule']:<28} {r['value']}  (needed {r['required']})")
        if pos is None:
            raise SystemExit(f"\n    No trade: {alert.outcome_summary}\n    (this is the result of the numbers in GOOD)")
        opened = {
            "side": pos.side, "symbol": pos.symbol, "quantity": pos.quantity, "product": pos.product,
            "entry_price": pos.entry_price, "stop_loss": pos.stop_loss, "target": pos.target,
            "status": pos.status, "is_paper": pos.is_paper, "entry_tag": pos.entry_tag,
        }  # fmt: skip
        show("    OUTPUT position", opened)
        print("    alert outcome:", alert.outcome_summary, "| decision:", decision.final_action)

        # 4b. the 3-minute exit check, after the price has reached the target
        now[0] += timedelta(minutes=33)
        broker.ltp = 1526.0
        print("\n4b. INPUT  33 minutes later the price is", broker.ltp)
        await c.exits.run()
        await c.charges.run()
        pos = await latest(Position)
        closed = {
            "status": pos.status, "exit_reason": pos.exit_reason, "exit_price": pos.exit_price,
            "gross_pnl": pos.realized_pnl, "charges": pos.charges_total, "net_pnl": pos.net_pnl,
        }  # fmt: skip
        show("    OUTPUT position", closed)

        # 4c. the AI says BUY, but the risk rules say no
        broker.ltp = MARKET["quote"]["last_price"]
        ai.replies = POOR_REWARD
        second = {**ALERT, "article_id": 43, "cluster_id": "another-story", "title": "Infosys wins a small order"}
        await deliver(second)
        await c.evaluator.dispatch()
        journal, alert = await latest(TradeJournal), await latest(Alert)
        print("\n4c. INPUT  a second alert where the AI's target is too close")
        print("    OUTPUT", alert.outcome_summary)
        print("    journal:", journal.explanation)
        result = {"consensus": consensus, "checks": decision.risk_result["checks"], "opened": opened, "closed": closed,
                  "rejected": alert.outcome_summary, "journal": journal.explanation}  # fmt: skip
        (OUT / "4_decision.json").write_text(json.dumps(result, indent=2, default=str), encoding="utf-8")
    finally:
        await c.aclose()


logging.disable(logging.WARNING)
with tempfile.TemporaryDirectory() as tmp:
    asyncio.run(run(Path(tmp)))
