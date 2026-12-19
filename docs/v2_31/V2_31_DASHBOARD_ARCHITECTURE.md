# V2.31 Dashboard Architecture

`app/admin_control_center.html` + 13 `/admin/intelligence/*` endpoints.

---

## 1. The one rule

> **The filter bar is the single source of truth, and every response
> states the window it actually used.**

This is the architectural answer to ROOT-01. The previous dashboard kept a
`loadedPanels` cache and, on a period change, reloaded only the *visible*
panel — so every other panel kept serving data from the previous period
with nothing on screen saying so. In the Control Center, changing any
filter calls `applyFilters()`, which clears the **entire** cache and
reloads the active section. And because every payload embeds the resolved
`window`, the header renders back the interval the server used rather than
the one the operator believes they set.

The old dashboard is fixed too (`invalidateAllPanelsAndReload`) and stays
fully functional — Section 12 forbids removing features during an
interface upgrade. The two are linked in both directions.

## 2. Request flow

```
browser
  ├── GET /admin/intelligence/filters        <- vocabularies, so the UI can
  │                                             never offer a period, origin or
  │                                             classification the backend rejects
  └── GET /admin/intelligence/<section>?period=&view=&language=&intent=&...
        └── _resolve_reporting_window()      <- ONE window resolver, 400 on a bad filter
        └── _resolve_origin_filter()         <- ONE origin filter, default = customer
        └── _ci_load()                       <- bounded JSONL scans
        └── app.customer_intelligence.*      <- ONE aggregation layer
        └── envelope()                       <- window + previous_window + provenance
```

Every section and **every export** goes through the same four steps. An
export cannot disagree with its section because it is built from the same
window resolver, the same origin filter and the same row builders.

## 3. Endpoints

| Endpoint | Scope | Section |
|---|---|---|
| `GET /admin/intelligence/filters` | READ | filter vocabularies |
| `GET /admin/intelligence/overview` | READ | 15 Executive Overview |
| `GET /admin/intelligence/conversations` | READ | 16 Conversation Explorer |
| `GET /admin/intelligence/quality` | READ | 17 AI Quality Center |
| `POST /admin/intelligence/quality/reviews` | **OPERATIONS** | 17 record a review |
| `GET /admin/intelligence/commerce` | READ | 18 Commerce Intelligence |
| `GET /admin/intelligence/demand` | READ | 34/35 Product Demand |
| `GET /admin/intelligence/recipes` | READ | 36 Recipe Intelligence |
| `GET /admin/intelligence/faq` | READ | 37 FAQ & Knowledge |
| `GET /admin/intelligence/languages` | READ | 38 Multilingual |
| `GET /admin/intelligence/releases` | READ | 40 Release Monitoring |
| `GET /admin/intelligence/alerts` | READ | 41 Alerts & Opportunities |
| `GET /admin/intelligence/system` | READ | System Health |
| `GET /admin/intelligence/export` | READ | 20 Reports & Exports |

Recording a review is OPERATIONS, not PROMOTION: it writes durable state,
but it can never change what is live for customers, so it must not require
the scope that can.

## 4. Sections and their data sources

| # | Section | Sources |
|---|---|---|
| 1 | Executive Overview | questions + errors + audit (latency) + events (funnel) |
| 2 | Customer Conversations | questions ⋈ audit ⋈ events ⋈ reviews, on `interaction_id` |
| 3 | AI Quality Center | automatic signals over questions ⋈ audit; human reviews |
| 4 | Commerce Intelligence | events (deduplicated) |
| 5 | Product Demand | no-result questions + direct catalog evidence |
| 6 | Recipe Intelligence | recipe-intent questions + recommendation decisions |
| 7 | FAQ & Knowledge | questions + `is_support_intent_query()` + knowledge counts |
| 8 | Multilingual | questions grouped by detected language |
| 9 | Behavioral Intelligence | **the pre-existing** `/admin/analytics/behavioral-rankings` + commerce |
| 10 | Release Monitoring | questions grouped by `app_version` |
| 11 | Alerts & Opportunities | `app.intelligence_alerts.evaluate()` over the above |
| 12 | Reports & Exports | `app.intelligence_export` |
| 13 | System Health | release identity, durability flags, stream sizes |
| 14 | Admin Tools | links to the original dashboard; embeddings rebuild |

Section 9 deliberately calls the **existing** ranking endpoint rather than
recomputing anything: there must be exactly one ranking implementation.
It presents "Ranking CTR (smoothed)" and "observed click rate" as two
clearly distinct columns, because the December audit showed an operator
cannot tell them apart when both are labelled CTR.

## 5. Global filters

`period` · `start`/`end` · `view` · `traffic_origin` · `language` ·
`intent` · `response_status` · `q` · `app_version` · `catalog_version` ·
`offset`/`limit`.

`view` is the traffic control:

| `view` | Origins included |
|---|---|
| `customer` **(default)** | REAL_CUSTOMER |
| `raw` | everything |
| `tests` | ADMIN_TEST, DEVELOPMENT_TEST, GOLDEN_EVALUATION, PRODUCTION_SMOKE |
| `unknown` | UNKNOWN_ORIGIN |

An unqualified request gets the **customer** view. Unfiltered traffic
presented as customer data is the original defect, so it must be asked for
explicitly.

## 6. Honesty rules enforced in the API, not just the UI

* `verified_purchases` and `revenue` are `{"available": false, "reason":
  "no verified purchase integration exists in this service"}` in every
  section that mentions them.
* `uninstrumented_events` is returned with the funnel, so an operator can
  see which canonical events have no source.
* `provenance.customer_only_reliable` is `false` whenever any record in
  the window lacks provenance, and the UI renders a banner explaining that
  customer figures are a lower bound.
* `truncated` is returned whenever a scan hit `MAX_SCAN_RECORDS`.
* `causality.asserted` is `false` on Release Monitoring.
* `catalog_mutation.performed` is `false` on Product Demand.
* `publication.performed` is `false` on FAQ & Knowledge.
* `translation.performed` is `false` on Multilingual.
* `production_effect.changes_production` is `false` on AI Quality Center.

These are asserted by `tests/test_control_center_v2_31b.py`, so a future
change that starts quietly inferring revenue, publishing FAQ content or
mutating the catalog fails a test rather than shipping.

## 7. Frontend

Dependency-free: no framework, no chart library, no CDN. One HTML file,
~1100 lines, served by the existing `UTF8StaticFiles` mount.

* **Responsive** — the 232 px sidebar collapses to a horizontal scroller
  below 900 px; every table sits in an `overflow-x` wrapper.
* **States** — loading (spinner), empty, error and
  "unavailable (with reason)" are all distinct renderings. A KPI with a
  `null` value renders the word *nedostupné* plus the reason, never `0`.
* **Out-of-order responses** — every section load takes a monotonically
  increasing sequence number and discards its own result if a newer
  request has started. Async request ordering was one of the ROOT-01
  suspects named in the brief; this removes it as a possibility.
* **Charts** — the daily-activity chart is plain flex-box divs with a
  nested failure segment. A charting dependency would have to be served
  from a CDN this service does not allow.
* **Token handling** — held in `sessionStorage` only, cleared by *Lock*,
  cleared automatically on any 401, and never written into a URL.

## 8. Pagination and bounds

| Bound | Value | Where |
|---|---|---|
| Records held per report | 200 000 | `customer_intelligence.MAX_SCAN_RECORDS` |
| Conversation page size | ≤ 200 | `paginate()` |
| Export rows | ≤ 50 000 | `intelligence_export.MAX_EXPORT_ROWS` |
| Product engagement rows | ≤ 200 | `product_engagement()` |
| Demand rows | ≤ 200 | `demand_rows()` |

Exceeding a bound reports `truncated: true` rather than silently cutting
off. Server-side pagination is new: the baseline admin readers were
`limit`-capped but offset-less, so page 2 of a conversation list did not
exist.

## 9. What was deliberately not built

| Asked for | Decision |
|---|---|
| XLSX export | **Not built.** It needs a spreadsheet writer dependency (openpyxl/xlsxwriter) this service does not carry. Reported as unavailable with the reason and the CSV/JSON alternatives, rather than emitting a CSV with an `.xlsx` extension. |
| Scheduled report delivery | **Not built.** `EXTERNAL_NOTIFICATION_ACTIVATION_ALLOWED = FALSE`. Report *generation* exists through the export endpoint; no email, webhook or scheduler is wired. |
| Automatic fixes from analytics | **Not built**, by design (Section 42). A review records an observation; acting on it is a separate human act. |
