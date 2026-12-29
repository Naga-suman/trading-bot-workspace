"""STEP 1 (news-signals): a news article goes in, an alert comes out.

Real: ticker matcher, topic rules, catalyst/urgency rules, alert decision, alert payload.
Simplified: the small word-list sentiment model instead of FinBERT (no 400 MB download), and no
PostgreSQL, so the article id and story cluster id are fixed sample values.
"""

import asyncio
import json
import os
from datetime import UTC, datetime
from pathlib import Path
from uuid import UUID

from app.alerts import build_alert_payload
from app.config import BASE_DIR, Settings
from app.enrichment.signals import SignalInput, build_analyzer, should_alert
from app.enrichment.tickers import TickerMatcher
from app.enrichment.topics import TopicTagger

OUT = Path(os.environ["SAMPLE_OUT"])
ARTICLE = {
    "title": "Infosys Q3 net profit jumps 18%, beats estimates on strong deal wins",
    "body": "Infosys reported a record quarter. Net profit rose 18% YoY and revenue grew 9%. "
    "The IT major also raised its growth guidance.",
    "source_name": "moneycontrol",
    "url": "https://www.moneycontrol.com/news/business/infosys-q3-sample.html",
    "published_at": "2026-12-14T04:20:00+00:00",  # Monday 09:50 IST
}


async def main() -> None:
    settings = Settings(_env_file=None, sentiment_backend="lexicon", ollama_enabled=False)
    now = datetime(2026, 12, 14, 4, 24, tzinfo=UTC)  # 09:54 IST: the market is open
    published = datetime.fromisoformat(ARTICLE["published_at"])
    print("INPUT  article:", json.dumps(ARTICLE, indent=2))

    matcher = TickerMatcher.from_file(BASE_DIR / "data/nse_symbol_master.json", set(settings.ambiguous_tickers))
    tickers = matcher.match(ARTICLE["title"], ARTICLE["body"])
    topics = TopicTagger.from_file(BASE_DIR / "config/topic_rules.yaml").tag(ARTICLE["title"], ARTICLE["body"])
    [signal] = await build_analyzer(settings).analyze(
        [SignalInput(ARTICLE["title"], ARTICLE["body"], tickers, topics, published, now)]
    )
    print("\nENRICHED  tickers:", tickers, " topics:", topics, " sentiment:", signal.sentiment_score)
    print("          metadata:", json.dumps(signal.trading_metadata))

    alerting = should_alert(signal.sentiment_score, signal.trading_metadata, settings.alert_sentiment_threshold)
    print("\nDECISION  should_alert ->", alerting)
    if not alerting:
        raise SystemExit("This article is not important enough to alert; change ARTICLE and try again.")

    signal.trading_metadata["is_first_report"] = True  # set by the clustering stage in the real pipeline
    alert = build_alert_payload(
        article_id=42, cluster_id=UUID("9f1c0000-0000-4000-8000-000000000042"), title=ARTICLE["title"],
        source_name=ARTICLE["source_name"], canonical_url=ARTICLE["url"], tickers=tickers, topics=topics,
        sentiment_score=signal.sentiment_score, trading_metadata=signal.trading_metadata,
        published_at=published, ingested_at=now,
    )  # fmt: skip
    (OUT / "1_alert.json").write_text(json.dumps(alert, indent=2), encoding="utf-8")
    print("\nOUTPUT  alert for the Redis stream news:trading_signals:stream:", json.dumps(alert, indent=2))


asyncio.run(main())
