# Trend radar

The trend radar turns external signals into at most two explainable editorial candidates per
scan. The API, scheduler and trend worker keep workflow orchestration outside n8n while
PostgreSQL remains the source of truth.

## Flow

1. `POST /commands/trend-scan` requires an `Idempotency-Key` header and stores a
   `trend.scan.requested` envelope in `outbox_messages`.
2. The scheduler relay publishes committed outbox rows to `orbita.commands.trend` and marks
   them as published only after Redis accepts the message.
3. The trend worker collects configured RSS feeds, YouTube Data API results and, when
   configured, an approved Google Trends-compatible provider.
4. Collector failures are isolated. Successful signals are normalized and persisted even when
   another provider is unavailable.
5. Stable source keys, canonical URLs and title similarity group repeated coverage into a
   cluster. Entities and every metric snapshot remain queryable in PostgreSQL.
6. The worker calculates velocity, acceleration, engagement, Brazilian relevance, niche fit,
   freshness, saturation and content-gap signals. The full score explanation is stored with the
   candidate.
7. Blocked categories, excessive risk, expired news and weak scores are rejected with an
   explicit reason. At most two distinct clusters become approved topics.
8. Topic creation, `topic.discovered` outbox persistence and `processed_messages` insertion
   commit atomically. Redis acknowledgement happens only after that commit.

Delivery is at least once. `processed_messages`, source/stable-key uniqueness, snapshot
uniqueness and outbox idempotency keys make retries safe.

## Configuration

Configure collectors with runtime environment variables. Secrets must never be added to the
repository or ClickUp.

- `TREND_RSS_FEEDS`: comma-separated HTTPS feed URLs. When unset, the worker uses verified
  Brazilian feeds from Tecnoblog, Canaltech, Olhar Digital and Agência Brasil. Results are
  balanced across feeds so one large source cannot consume the entire scan limit.
- `YOUTUBE_API_KEY`: optional YouTube Data API credential.
- `GOOGLE_TRENDS_PROVIDER_URL`: optional approved provider endpoint returning an `items` array.
- `TREND_CACHE_TTL_SECONDS`: in-process provider cache and rate-limit window.
- `TREND_MINIMUM_SCORE`, `TREND_MAXIMUM_RISK_SCORE`, `TREND_MAXIMUM_AGE_HOURS` and
  `TREND_PUBLICATIONS_PER_DAY`: editorial queue limits.
- `TREND_WEIGHT_*`: scoring weights. Values must total `1.0`; invalid totals stop the worker
  before it consumes commands.

The Google Trends provider response accepts the following additive item fields:

```json
{
  "items": [
    {
      "id": "stable-provider-id",
      "title": "Assunto em crescimento",
      "url": "https://example.com/source",
      "category": "tecnologia",
      "published_at": "2026-08-01T12:00:00Z",
      "views": 10000,
      "rank": 1,
      "keywords": ["ia", "brasil"]
    }
  ]
}
```

## Operational command

```bash
curl -X POST http://localhost:8000/commands/trend-scan \
  -H 'Content-Type: application/json' \
  -H 'Idempotency-Key: trend-scan:2026-08-01:technology' \
  -d '{"categories":["tecnologia","ia"],"country":"BR","language":"pt-BR","limit":20}'
```

Repeating the request with the same key returns the original command identifier instead of
creating another scan.
