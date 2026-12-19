# V2.31 Analytics Architecture

How a customer question becomes a number in the Control Center, and which
guarantees hold at each step.

---

## 1. The streams (unchanged in shape, extended in content)

V2.31 adds **no new analytics stream**. It extends two existing writers
additively and introduces one small human-authored store.

```
POST /chat
  └── app.main._chat_internal()              <- binds request provenance
        ├── app.main._chat_impl()            <- routing cascade
        │     └── log_question()             -> question_analytics.jsonl   [EXTENDED]
        ├── app.customer_audit.capture_customer_turn()
        │                                    -> customer_audit.jsonl       [unchanged]
        └── app.search_quality.record_...()  -> search_quality.jsonl       [unchanged]

POST /events
  └── app.main.log_event()                   -> events.jsonl               [EXTENDED]

errors        -> backend_errors.jsonl            [unchanged]
decisions     -> recommendation_decisions.jsonl  [unchanged]
human review  -> quality_reviews.jsonl           [NEW, operator-written]
```

Every path resolves through `app/storage_paths.py`, so a single
`FOODLAND_DATA_DIR` keeps all of them on the Railway volume. Production
already has this configured (BASELINE-02).

## 2. The correlation key

`interaction_id` is minted once per `/chat` request in `_chat_internal()`
(V2.15b) and now reaches **every** terminal branch. V2.31a threaded it
into the seven `workflow_executor` handlers that logged without one and
into both recipe branches.

This is why V2.31 needs no new stream. The Control Center reconstructs a
full conversation row by joining:

```
question_analytics.jsonl   what was asked, how it was routed, how many products
        │  interaction_id
        ├── customer_audit.jsonl    the ACTUAL customer-visible answer, latency, status
        ├── events.jsonl            impressions / clicks / cart / feedback for that turn
        └── quality_reviews.jsonl   the human verdict, if one was recorded
```

A question with no matching audit row is reported as
`answer_availability: "not_recorded"`. It is **never** reconstructed:
Section 11 is explicit that answers never recorded remain unavailable.

## 3. Time

| Concern | Decision |
|---|---|
| Storage | UTC epoch seconds. Unchanged - every historical record stays readable. |
| Comparison | UTC epoch seconds. `ReportingWindow.contains()` is the only membership test. |
| Presentation | Europe/Bratislava, ISO-8601 with the real offset. |
| Daily buckets | Europe/Bratislava calendar date. `ts // 86400` would file 00:00-02:00 CEST under the previous day. |
| tz database | `zoneinfo` when the host has one; otherwise a documented EU-rule fallback. `timezone_source()` reports which, in `/health` and System Health. |

### Why a fallback instead of a `tzdata` dependency

Windows ships no IANA database and CPython bundles none, so a bare
`ZoneInfo("Europe/Bratislava")` raises on a developer machine - which
would make every analytics test environment-dependent. The fallback is
13 lines implementing the EU directive Slovakia has followed unchanged
since 1996, used only when no database exists, and it is tested against
both 2026 transition instants. A real tz database still wins wherever
there is one.

## 4. Reporting periods

`ReportingWindow` is a half-open `[start_ts, end_ts)` plus the metadata
needed to explain itself. Every analytics response embeds it, so a payload
always states the interval it describes.

| Period | Boundary | Reproducible |
|---|---|---|
| `24h` | rolling trailing 24 h, quantised to the minute | within a minute, labelled `rolling` |
| `7d` / `14d` / `30d` / `60d` / `90d` | Europe/Bratislava midnights; ends at start of tomorrow local | for the whole local day |
| `all` | unbounded below, bounded above at start of tomorrow local | yes |
| `custom` | inclusive local calendar dates | yes |

`days=N` still works and is proven to resolve to the *same* window as the
equivalent period key, so bookmarked URLs keep working. The old 90-day
clamp and the silent `days=0 -> 7` fallback are gone; an out-of-vocabulary
period is now HTTP 400, never a quiet default.

## 5. Provenance

```
ExecutionContext (server-resolved)  ─┐
FOODLAND_DEPLOYMENT_ENV             ─┼─> traffic_origin.classify() -> one of 7 labels
verified admin scope + declaration  ─┘
```

| ExecutionMode | production | non-production |
|---|---|---|
| CUSTOMER | `REAL_CUSTOMER` | `DEVELOPMENT_TEST` |
| ADMIN_TEST | `PRODUCTION_SMOKE` | `ADMIN_TEST` |
| EVALUATION | `GOLDEN_EVALUATION` | `GOLDEN_EVALUATION` |
| LEARNING / SHADOW | `AUTOMATED_TRAFFIC` | `AUTOMATED_TRAFFIC` |
| (absent) | `UNKNOWN_ORIGIN` | `UNKNOWN_ORIGIN` |

Rules that hold by construction:

* `REAL_CUSTOMER` can never be **declared**, only derived - it is absent
  from `ADMIN_DECLARABLE_ORIGINS`.
* An unauthenticated origin claim is ignored, not trusted.
* `deployment_env()` defaults to `development`, so an unconfigured host
  under-claims customers rather than over-claiming them. Railway's own
  `RAILWAY_ENVIRONMENT_NAME` is honoured automatically, so production
  classifies correctly with no new configuration.
* A record with **no** provenance is `UNKNOWN_ORIGIN`. Every pre-V2.31
  `question_analytics.jsonl` row therefore classifies as unknown, which is
  honest, and is why every response carries a `provenance` block and the UI
  shows a banner when `customer_only_reliable` is false.

### Reading provenance back

`classify_record()` precedence: stored `traffic_origin` → legacy
`execution_context` → `UNKNOWN_ORIGIN`. The legacy step is what keeps
V2.15d.3-era `events.jsonl` rows classifiable.

## 6. Events

`EventRequest.event_type` and `app/widget.js` are **unchanged**.
`app/analytics_events.py` maps the live names onto Section 10's canonical
vocabulary for reporting only.

| Live name | Canonical |
|---|---|
| `search_submit` | `question_submitted` |
| `impression` | `recommendation_impression` |
| `click` | `product_clicked` |
| `add_to_cart` (legacy) | `add_to_cart_attempt` *(lower bound - see below)* |
| `add_to_cart_attempt` | `add_to_cart_attempt` |
| `add_to_cart_confirmed` | `add_to_cart_confirmed` |
| `add_to_cart_failed` | `add_to_cart_failed` |
| `no_result` | `no_result` |
| `feedback` | `customer_feedback` |
| `autocomplete_select` | `autocomplete_select` |
| `conversion` | `conversion_signal_unverified` |

The legacy `add_to_cart` literal predates the attempt/confirmed split. It
maps to **attempt**, because every confirmed add is also an attempt - so
counting it as an attempt is a true lower bound, while counting it as a
confirmation would manufacture confirmations never observed. The funnel
reports `legacy_ambiguous_attempt_events` so the size of that
contribution is visible.

`conversion` is **not** a purchase. It is reported under its own
`conversion_signal_unverified` name and excluded from every purchase
metric.

### Events with no source in this build

`conversation_started`, `answer_generated`, `answer_delivered`,
`product_recommended`, `conversation_context_failure` are declared in
`UNINSTRUMENTED_EVENTS` and reported as *unavailable*, never as zero.
Conversations are derived from `session_id` and labelled
`conversations_basis: "session_id"` rather than presented as an
independently measured figure.

### Deduplication

Read-time dedup by `event_id` (`deduplicate()`) is the mechanism every
metric relies on: it holds across restarts, across workers, and
retroactively over rows already on disk, and it reports how many
duplicates it removed. A record **without** an `event_id` is never
collapsed - two genuine impressions of the same product are
indistinguishable without one, and collapsing them would under-count real
behaviour.

`EventWriteGuard` adds a best-effort write-time suppression so the log
also stays physically clean. It is explicitly process-local and no metric
depends on it.

## 7. Release identity

`/health` now carries a `release` block: app version, git commit
(Railway's `RAILWAY_GIT_COMMIT_SHA`, or `git rev-parse` locally, or
`null`), deployment environment, analytics schema version, catalog
snapshot (`<count>-<hash16>` over the ordered product id list) and the
knowledge-base version the data itself declares.

The catalog fingerprint hashes **ids only**, not whole product records, so
it changes when the assortment changes and not when a price does - which
is what makes it useful for "did the assortment differ between these two
releases?".

A value that cannot be established is `null`. An operator must be able to
tell *unknown* from *known to be X*.

## 8. Cost and safety on the customer path

| Addition | Cost on `/chat` |
|---|---|
| Provenance binding | one dataclass + one ContextVar set/reset |
| `catalog_snapshot()` | cached per catalog identity; one hash per feed refresh |
| Relevance gate document frequency | cached per catalog identity; one catalog pass per feed refresh |
| Relevance gate evaluation | tokenisation of the query and of at most `limit` products |
| `log_question` provenance fields | 8 extra keys in a line already being written |

No OpenAI call, no embedding, no network, and no new blocking dependency.
A write failure in any analytics path is caught and logged, never
propagated - the pre-existing contract, preserved.
