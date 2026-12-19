# V2.31 Implementation Plan

Derived from `V2_31_BASELINE_AUDIT.md`. Every item below traces to a
measured finding (ROOT-xx / BASELINE-xx), not to the roadmap alone. Items
the audit showed were already satisfied are listed as such rather than
re-built.

Branch: `feature/v2.31-customer-intelligence` from `main` @ `9c8d68b`.

---

## Principles applied throughout

1. **Reuse, never duplicate.** `app/execution_context.py` already owned
   execution modes, `app/admin_auth.py` already owned scoped
   authorization, `app/customer_audit.py` already recorded real answers,
   `app/storage_paths.py` already owned durability, `app/behavioral.py`
   already owned ranking. V2.31 adds *reporting vocabularies* over those,
   in one direction only, and adds no second implementation of any of
   them.
2. **Unavailable is not zero.** Any metric this build cannot measure is
   returned as `{"available": false, "value": null, "reason": "..."}`.
3. **Every rate ships its denominator.**
4. **A record with no provenance is never a customer.**
5. **Narrowest scope that fixes the measured defect.** Where a wider
   change was tried and did not actually fix the finding, it was reverted
   and the finding was reported instead (see V2.31e).

## Stage map

| Stage | Scope | Primary findings addressed |
|---|---|---|
| V2.31a | Analytics foundation & data reliability | ROOT-02, ROOT-03, ROOT-04, ROOT-05, ROOT-06, BASELINE-01 |
| V2.31b | Customer Intelligence Control Center | ROOT-01, ROOT-07 |
| V2.31c | FAQ & customer support routing | ROOT-08 |
| V2.31d | Product & ingredient relevance | ROOT-09 |
| V2.31e | Recipe shopping & conversation context | investigation; one finding fixed upstream, three reported |
| V2.31f | Smart basket & commercial optimization | verification of V2.30 work |
| V2.31g | Product demand & knowledge intelligence | BASELINE-03 + demand classification |
| V2.31h | Continuous quality & release monitoring | BASELINE-01, alerting |
| V2.31i | Final integration, security & release validation | all |

---

## V2.31a — Analytics Foundation

### New modules

| Module | Responsibility | Why not in an existing module |
|---|---|---|
| `app/analytics_time.py` | UTC storage, Europe/Bratislava presentation, DST-correct local-day arithmetic | There was no timezone code on the server at all; putting it in `main.py` would make it untestable in isolation |
| `app/analytics_window.py` | One `ReportingWindow` for every reader and export | The old `days: int` parameter had no single owner - each endpoint re-derived it |
| `app/traffic_origin.py` | Section 8's seven canonical origins, derived from `ExecutionContext` | A *reporting* vocabulary; `execution_context.py` stays the single source of execution modes |
| `app/analytics_provenance.py` | Per-request provenance block, bound once per request | Avoids threading five arguments through thirteen `log_question()` call sites |
| `app/analytics_events.py` | Section 10 canonical event names, read-time dedup, honest funnel | A reporting vocabulary over `events.jsonl`; `EventRequest` is unchanged |
| `app/release_identity.py` | App version, commit, catalog/knowledge/schema identity | BASELINE-01 - none of this existed anywhere |

### Changes to existing code

| File | Change | Finding |
|---|---|---|
| `app/workflow_executor.py` | `matches_count` now reflects the products actually shown in **both** recipe branches; `interaction_id` added | ROOT-05 |
| `app/workflow_executor.py` | `interaction_id` threaded into seven handlers that logged without one | Section 9 correlation |
| `app/main.py::log_question` | Additive provenance block + optional `no_result_reason` | ROOT-04 |
| `app/main.py::log_event` | `traffic_origin`, schema/app version, best-effort write-time dedup | ROOT-04, ROOT-06 |
| `app/main.py::_chat_internal` | Binds request provenance in a `finally`-guaranteed scope | ROOT-04 |
| `app/main.py::health` | New `release` block | BASELINE-01 |
| `app/admin_dashboard.html` | Period change invalidates **every** panel, not just the visible one | ROOT-01 |

### Explicitly out of scope

* No change to what `app/behavioral.py` reads. Section 8 asks for
  contamination to be *assessed*; Section 19 forbids resetting ranking
  without authorization. The Control Center reports the contamination; the
  ranking inputs are untouched.
* No new analytics stream. Answer status, latency and recorded answers
  already live in `customer_audit.jsonl` and the search-quality trace, and
  are **joined on `interaction_id`** rather than copied.
* `log_question()` still writes immediately. Deferring the write to attach
  post-hoc fields would change a side-effect ordering that
  `tests/test_commerce_pipeline_v2_13f_a.py` deliberately freezes.

## V2.31b — Control Center

* `app/customer_intelligence.py` - aggregation for every section.
* `app/quality_review.py` - append-only human review store, separate
  automatic-signal vocabulary.
* `app/intelligence_alerts.py` - Section 41 alerts with evidence,
  thresholds and minimum sample sizes.
* `app/intelligence_export.py` - CSV/JSON exports with formula-injection
  protection and a field denylist.
* 13 new `/admin/intelligence/*` endpoints (12 READ, 1 OPERATIONS).
* `app/admin_control_center.html` - the 14-section interface.
* `app/admin_dashboard.html` kept fully functional, with a link across.

## V2.31c — Support routing

* `app/support_routing.py` - 11 support topics, markers verified to have
  zero blast radius against `data/products.json`, escalation answers in all
  seven storefront languages.
* `is_faq_intent()` **widened** with the support vocabulary rather than a
  second routing path.
* New escalation branch for topics about a specific customer's own order
  or account, which this service has no integration to read.
* Weak FAQ matches suppressed for topics with zero knowledge-base records,
  so a blocked-account question can no longer be answered with the
  registration FAQ.
* Three precise FAQ-retrieval shortcuts (discount coupon, company
  purchase, free-shipping `zdarma` spelling).

## V2.31d — Relevance

* `app/relevance_gate.py` - the V2.30m gate, first implementation.
* Applied to the two structured-retrieval arms of the plain product-search
  path only.
* Four independent false-positive guards, every one of them derived from a
  regression the gate itself caused during development.

## V2.31e / V2.31f — Recipe, context, basket

Investigation stage. See `V2_31_RECIPE_AND_BASKET_REPORT.md`. The V2.30
grounded-scaling, package-count and bulk-pack work was **verified to be
present and working** and was not modified. Four context defects were
reproduced; one candidate fix was implemented, measured as
neither necessary nor sufficient, and **reverted** rather than shipped.

## V2.31g / V2.31h — Demand, knowledge, release monitoring

Delivered as Control Center sections plus
`app/intelligence_alerts.py`; catalog parity reported from
`release_identity.catalog_snapshot()`.

## V2.31i — Validation

Full suite, golden evaluation, conversation evaluation, security review,
documentation, release checklist. No push, no deploy, no production
change - per the authorization matrix.
