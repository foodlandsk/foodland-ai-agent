# V2.31 Analytics Data Dictionary

Every field this release reads or writes. `[NEW]` marks a field V2.31
adds; everything else predates it and is unchanged.

Analytics schema version: **2** (`release_identity.ANALYTICS_SCHEMA_VERSION`).
Records written before this release carry no `analytics_schema_version`
and are normalised to **1** (`LEGACY_ANALYTICS_SCHEMA_VERSION`) by
readers.

---

## 1. `question_analytics.jsonl` — one row per customer question

Writer: `app.main.log_question()`. Path: `ANALYTICS_LOG_PATH`, else
`<FOODLAND_DATA_DIR>/question_analytics.jsonl`.

| Field | Type | Meaning | Notes |
|---|---|---|---|
| `ts` | int | UTC epoch seconds | the only time unit stored |
| `client_hash` | str(24) | salted sha256 of the client key | never the raw key or IP |
| `message` | str(≤1000) | the customer's question | PII-redacted at write time |
| `matches_count` | int | products the customer was actually shown | **fixed in V2.31a for both recipe branches** (ROOT-05) |
| `intent` | str | executed legacy intent | |
| `session_id` | str | anonymous session | |
| `primary_intent` | str | canonical `CustomerIntent` intent | V2.1 |
| `subject` | str | resolved subject / dish / support topic | |
| `interaction_id` | str(16) | per-request correlation id | **now present on every branch** (V2.31a) |
| `traffic_origin` | str | one of the 7 canonical origins | `[NEW]` |
| `execution_context` | str | the `ExecutionMode` this ran under | `[NEW]` on this stream |
| `language` | str | detected query language | `[NEW]` |
| `app_version` | str | application version | `[NEW]` |
| `git_commit` | str/null | commit of the running code | `[NEW]`, null when unknowable |
| `catalog_version` | str | `<count>-<hash16>` | `[NEW]` |
| `knowledge_version` | str/null | the knowledge base's own version string | `[NEW]` |
| `analytics_schema_version` | int | `2` | `[NEW]` |
| `no_result_reason` | str(≤64) | why nothing was returned | `[NEW]`, present only when known |
| `ip` | str | raw client key | pre-existing, written **only** when `ANALYTICS_INCLUDE_IP=true` (default false). Never exposed by any Control Center view. |

### `no_result_reason` values currently emitted

| Value | Emitted by |
|---|---|
| `IDENTITY_UNRESOLVED` | reserved for the relevance gate; **not emitted while the gate is in shadow mode** |

The field is otherwise absent. It is deliberately not back-filled with a
guess for historical rows.

## 2. `events.jsonl` — engagement

Writer: `app.main.log_event()`. Path: `EVENTS_LOG_PATH`.

| Field | Type | Notes |
|---|---|---|
| `ts`, `client_hash`, `session_id` | | as above |
| `event_type` | str | the **raw** literal; unchanged vocabulary |
| `query` | str/null | PII-redacted, ≤300 chars |
| `product_sku`, `product_skus`, `position`, `rating` | | pre-existing |
| `interaction_id`, `decision_id`, `event_id`, `result_set_id` | str/null | correlation; `event_id` now used for dedup |
| `execution_context` | str/null | V2.15d.3 |
| `learning_eligible` | bool | V2.15d.3; **unchanged semantics** |
| `traffic_origin` | str | `[NEW]` |
| `analytics_schema_version` | int | `[NEW]` |
| `app_version` | str | `[NEW]` |

`learning_eligible` is deliberately untouched: it is what
`app/behavioral.py`, `app/fbt.py` and `app/learning_signals.py` read, and
V2.31 does not change ranking inputs.

## 3. `customer_audit.jsonl` — the answer the customer saw

Writer: `app.customer_audit.capture_customer_turn()`. **Unchanged by
V2.31.** Fields: `ts`, `conversation_hash`, `question`, `answer`,
`status_code`, `latency_ms`, `interaction_id`, `decision_id`,
`result_set_id`, `intent`, `workflow_id`, `response_mode`, `has_more`,
`matching_total`, `displayed_count`, `cross_sell_eligible`,
`product_groups.{products,cross_sell}[]` with an allowlisted per-product
field set.

This is the source of every recorded answer, latency and status in the
Control Center, joined on `interaction_id`.

**Known gap, reported not fixed:** this record carries no `language`, no
`traffic_origin`, no `app_version` and no price/availability provenance.
Adding them would be additive and is recommended for a follow-up; V2.31
does not change this writer because the question stream already carries
those fields and the join supplies them.

## 4. `quality_reviews.jsonl` — human review decisions `[NEW]`

Writer: `app.quality_review.record_review()`. Path:
`QUALITY_REVIEW_LOG_PATH`. Append-only; the latest row per
`interaction_id` is the current verdict and earlier rows are retained.

| Field | Type | Notes |
|---|---|---|
| `ts` | int | |
| `interaction_id` | str | the turn being reviewed; required |
| `classification` | str | one of 11 (`CORRECT` … `UNVERIFIABLE`) |
| `severity` | str | `CRITICAL`/`HIGH`/`MEDIUM`/`LOW` |
| `review_status` | str | `OPEN`/`CONFIRMED`/`REJECTED`/`FIXED` |
| `problem_description` | str(≤2000) | |
| `evidence` | str(≤4000) | **required** for `HALLUCINATION`, `WRONG_PRODUCT`, `TECHNICAL_ERROR` |
| `recommended_correction` | str(≤2000) | |
| `related_faq` | str(≤200) | |
| `related_products` | list[str] | ≤50 |
| `affected_version` | str | defaults to the current app version |
| `regression_candidate` | bool | |
| `reviewer_id` | str(16) | salted hash of the reviewer name - never the name |
| `source` | str | always `HUMAN_REVIEW` |

## 5. `relevance_gate_shadow.jsonl` — shadow observations `[NEW]`

Writer: `app.main._observe_relevance_gate()`. Path:
`RELEVANCE_GATE_SHADOW_LOG_PATH`. Written only when the gate *would* have
fired. Customer results are unaffected.

| Field | Type |
|---|---|
| `ts`, `client_hash` | |
| `message` | PII-redacted, ≤300 chars |
| `identity_tokens`, `generic_tokens` | list[str] |
| `visible_product_count` | int |
| `app_version` | str |

## 6. Unchanged streams

`backend_errors.jsonl`, `recommendation_decisions.jsonl`,
`search_quality.jsonl`, `taxonomy_shadow.jsonl` — read by V2.31, written
exactly as before.

---

## 7. Canonical vocabularies

### Traffic origin (`app/traffic_origin.py`)

`REAL_CUSTOMER`, `ADMIN_TEST`, `DEVELOPMENT_TEST`, `GOLDEN_EVALUATION`,
`PRODUCTION_SMOKE`, `AUTOMATED_TRAFFIC`, `UNKNOWN_ORIGIN`.

Grouping sets: `CONFIRMED_CUSTOMER_ORIGINS` = {REAL_CUSTOMER};
`TEST_ORIGINS` = {ADMIN_TEST, DEVELOPMENT_TEST, GOLDEN_EVALUATION,
PRODUCTION_SMOKE}; `AUTOMATED_ORIGINS` = {AUTOMATED_TRAFFIC};
`UNKNOWN_ORIGINS` = {UNKNOWN_ORIGIN}.

### Canonical events (`app/analytics_events.py`)

Instrumented: `question_submitted`, `recommendation_impression`,
`product_clicked`, `add_to_cart_attempt`, `add_to_cart_confirmed`,
`add_to_cart_failed`, `no_result`, `customer_feedback`,
`autocomplete_select`, `conversion_signal_unverified`.

Declared but **uninstrumented** in this build (reported as unavailable,
never zero): `conversation_started`, `answer_generated`,
`answer_delivered`, `product_recommended`,
`conversation_context_failure`.

### Quality classifications (`app/quality_review.py`)

`CORRECT`, `PARTIALLY_CORRECT`, `WRONG_PRODUCT`, `WRONG_INTENT`,
`INCOMPLETE`, `NO_ANSWER`, `HALLUCINATION`, `CATALOG_GAP`,
`KNOWLEDGE_GAP`, `TECHNICAL_ERROR`, `UNVERIFIABLE`.

### Automatic signals (separate vocabulary, never a verdict)

`SIGNAL_NO_RESULT`, `SIGNAL_ANSWER_NOT_RECORDED`, `SIGNAL_BACKEND_ERROR`,
`SIGNAL_HIGH_LATENCY` (> 2000 ms), `SIGNAL_NEGATIVE_FEEDBACK`,
`SIGNAL_UNKNOWN_INTENT`. `HALLUCINATION` is deliberately **absent**: no
automatic check in this codebase can produce the evidence Section 17
requires for it.

### Demand classifications (`app/customer_intelligence.py`)

`EXACT_PRODUCT_NOT_FOUND`, `PRODUCT_EXISTS_SEARCH_FAILED`,
`PRODUCT_OUT_OF_STOCK`, `PRODUCT_HIDDEN`, `CATEGORY_MISMATCH`,
`SYNONYM_MISSING`, `AMBIGUOUS_QUERY`,
`UNSUPPORTED_DIETARY_REQUIREMENT`, `UNKNOWN_REASON`.

`EXACT_PRODUCT_NOT_FOUND` is returned **only** when a direct catalog scan
reports zero matching products. Section 34's rule — never classify a
product as missing because semantic search found nothing — is enforced
structurally, not by convention: the classifier takes catalog evidence as
an injected lookup, and the lookup is a title/description scan, not a call
into retrieval.

### Support topics (`app/support_routing.py`)

`order_cancellation`, `order_tracking`, `account_blocked`,
`account_access`, `registration`, `discount_code`, `b2b_pricing`,
`complaint`, `invoice`, `payment_methods`, `human_support`, `greeting`.

---

## 8. Metric conventions

| Convention | Shape |
|---|---|
| Unavailable metric | `{"available": false, "value": null, "reason": "..."}` |
| Available metric | `{"available": true, "value": <x>}` |
| Rate | `<name>` plus `<name>_denominator`; `null` when the denominator is 0 |
| Period-over-period | `{current, previous, delta, delta_pct}`; `delta_pct` is `null` when the previous value is 0 |
| Window | always embedded as `window`, with `previous_window` |
| Provenance | always embedded as `provenance`, with `customer_only_reliable` |

## 9. Environment variables

| Variable | Default | Purpose |
|---|---|---|
| `FOODLAND_DATA_DIR` | tempdir | base for every runtime path (pre-existing) |
| `QUALITY_REVIEW_LOG_PATH` | `<data dir>/quality_reviews.jsonl` | `[NEW]` |
| `RELEVANCE_GATE_SHADOW_LOG_PATH` | `<data dir>/relevance_gate_shadow.jsonl` | `[NEW]` |
| `RELEVANCE_GATE_MODE` | `shadow` | `[NEW]` — recorded on observations for traceability; **no enforcement path is implemented**, so other values change nothing |
| `FOODLAND_DEPLOYMENT_ENV` | `RAILWAY_ENVIRONMENT_NAME`, else `development` | `[NEW]` — drives REAL_CUSTOMER vs DEVELOPMENT_TEST |
| `FOODLAND_DEPLOYED_AT` | unset | `[NEW]`, optional deployment timestamp |
| `ADMIN_READ_TOKEN` / `ADMIN_OPERATIONS_TOKEN` / `ADMIN_PROMOTION_TOKEN` | unset | pre-existing scoped admin auth |

No new variable is **required**: every one has a safe default, and
`FOODLAND_DEPLOYMENT_ENV` is satisfied automatically on Railway by
`RAILWAY_ENVIRONMENT_NAME`.
