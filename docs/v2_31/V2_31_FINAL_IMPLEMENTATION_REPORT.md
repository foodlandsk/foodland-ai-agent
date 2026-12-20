# V2.31 Final Implementation Report

Foodland AI Seller — Customer Intelligence, AI Seller Quality, Commerce
Optimization & Admin Control Center.

Branch `feature/v2.31-customer-intelligence`, base `main` @ `9c8d68b`,
app version `2.31.0`. **Nothing pushed, nothing deployed, no production
configuration changed.**

---

## 1. Executive summary

### The single most valuable finding

The December 2026 audit reported a 14.2 % no-result rate and, inside it,
**31 no-results out of exactly 31 recipe shopping questions — 100 %**.
That figure is a recording artifact, not a customer experience.
`app/workflow_executor.py` logged a hardcoded `matches_count=0` for the
recipe shopping workflow in both its branches, and
`is_no_result_event()` counts any `recipe_to_products` record with zero
matches as a failure. Every successful recipe shopping turn was therefore
recorded as a customer-facing failure.

Verified: *"Chcem robit Pad Thai pre 6. Co potrebujem?"* returns a
complete shopping list with 5 products — and used to record
`matches_count: 0`.

At least 31 of the 55 no-results were artifacts. Foodland's recipe
shopping was being reported as catastrophically broken while it was
working. That is now fixed, and it is the clearest single business value
in this release: the company can stop solving a problem it did not have.

### What else changed for customers

Seven of nine reproduced support questions now answer correctly instead of
returning iced teas, plastic menu boxes, or "I did not find an exact
product":

* order cancellation and blocked accounts get an honest escalation to the
  real support channel instead of a product search;
* the discount-coupon and company-purchase FAQs — which Foodland already
  had — are now actually reachable;
* *"Kedy je doprava zdarma"* returns the 49 € threshold instead of a list
  of couriers, closing a one-word spelling gap against
  *"doprava zadarmo"*.

### What an operator can now do that they could not

Read the actual answer a specific customer received, see which period and
which traffic a number describes, tell a confirmed customer from a test,
tell "not recorded" from "no answer", tell a genuinely absent product from
a retrieval failure, and know which code version produced any of it.

### Remaining risk, stated plainly

The ingredient relevance gate is **implemented but not enforcing**. Corpus
validation showed it would delete correct answers for misspelled and
non-Slovak product names. Four conversation-context defects are
reproduced and reported, not fixed. One candidate fix was implemented,
measured, and reverted. Details in §6.

## 2. Starting state

| Item | Value |
|---|---|
| Repository HEAD | `9c8d68b0ada0fffe6bd77d5d3db664f884a2428a` |
| Deployed production version | **not verifiable** — `/health` exposed no version, commit or catalog identity (BASELINE-01). Withheld rather than guessed. |
| Production catalog | 2445 products; durable storage configured at `/data/foodland-ai-agent` |
| Evaluation fixture | 2140 products, 2026-08-14 — **305 behind production** |
| Baseline suite | 3267 passed, 2 skipped, 0 failed |
| Baseline golden | 58/58 |
| Baseline conversation | 7/7 |
| Baseline latency | p50 112.67 ms / p95 504.05 ms / p99 1084.27 ms |
| `AGENTS.md` / `CLAUDE.md` | do not exist; project instructions live in `docs/` and module docstrings |

Twelve findings were measured before any code was written: ROOT-01…09
and BASELINE-01…03. Each is reproducible from a command recorded in
`V2_31_BASELINE_AUDIT.md`.

## 3. Quality verification

### Final gates

```
python scripts/run_evaluation.py --full
  -> Gate: PASS
     Golden cases        58/58 (100.0%)
     Conversation cases   7/7  (100.0%)
     Context contamination rate 0.000
     Avg eligibility precision  1.0
     Avg precision@5            1.0
     Avg recall@5               0.4685597391577106   (BIT-IDENTICAL to baseline)
     MRR                        1.0
     Taxonomy coverage          0.467
     Latency p50/p95/p99 (ms)   116.98 / 521.71 / 933.31
```

```
python -m pytest -q --basetemp=<scratch>      (six interleaved chunks)
  -> 3635 passed, 2 skipped, 0 failed            (780 s)
     3267 baseline + 368 new = 3635, exactly
```

| Gate | Baseline | Final | Verdict |
|---|---|---|---|
| Unit + integration | 3267 / 2 / 0 | **3635 / 2 / 0** | +368 tests, 0 failures, totals reconcile exactly |
| Golden | 58/58 | **58/58** | held |
| Conversation | 7/7 | **7/7** | held |
| `recall@5` | 0.4685597391577106 | **0.4685597391577106** | **bit-identical** — no product recall was traded away |
| `precision@5`, MRR, eligibility | 1.0 | 1.0 | held |
| Latency p50/p95/p99 (ms) | 112.67 / 504.05 / 1084.27 | 116.98 / 521.71 / 933.31 | within variance; p99 improved |
| Context contamination | 0.000 | 0.000 | held |

`recall@5` being bit-identical is the strongest single piece of evidence
in this release: it proves the routing and relevance changes did not quietly
cost product recall anywhere the evaluation covers.

### Tests added

368 collected across four files (2 194 lines):

| File | Tests |
|---|---:|
| `tests/test_analytics_foundation_v2_31a.py` | 72 |
| `tests/test_control_center_v2_31b.py` | 180 |
| `tests/test_support_routing_v2_31c.py` | 61 |
| `tests/test_relevance_gate_v2_31d.py` | 55 |

**No existing test was modified, weakened, skipped or had an assertion
removed. No expected result was changed.**

### Six regressions caused and resolved

Every one was caught by a gate, not by inspection. Full detail in
`V2_31_REGRESSION_REPORT.md` §3.

| # | Caught by | Resolution |
|---|---|---|
| R1 | 2 FAQ-reachability tests | product-request guard for mixed intent |
| R2 | `rice_jasmine_002` | pack sizes excluded from identity tokens |
| R3 | **critical** `conv_sushi_matrix_001` | identity length + function-word guards |
| R4 | 3 `test_core.py` tests | lookup-scope cap + stem-prefix vocabulary |
| R5 | 30 then 13 full-suite failures | **gate moved to shadow mode** |
| R6 | own measurement | **reverted** — neither necessary nor sufficient |

### Two bugs in V2.31's own code, caught by V2.31's own tests

* `set_language()` wrote into the process-wide ContextVar default when
  nothing was bound — a cross-request leak on pooled worker threads.
* `/admin/intelligence/system` returned absolute filesystem mount paths.

## 4. Implementation results

### Change footprint

```
 app/admin_dashboard.html |   31 +-
 app/main.py              | 1417 +-
 app/workflow_executor.py |   83 +-
 3 files changed, 1519 insertions(+), 12 deletions(-)
```

Only **12 lines were removed** from the entire existing codebase. Twelve
new modules (3 909 lines) and one new interface (1 340 lines) carry
everything else. 1 519 of the 1 531 changed lines are additions.

> Note: the three modified files were briefly normalised to CRLF by the
> editing tooling, which inflated the apparent diff to 18 604 lines. Line
> endings were restored per-line against HEAD so the committed diff
> reflects real changes only.

### New modules

| Module | Lines | Responsibility |
|---|---:|---|
| `app/analytics_time.py` | 168 | UTC storage, Europe/Bratislava presentation, DST-correct local-day arithmetic |
| `app/analytics_window.py` | 323 | one `ReportingWindow` for every reader and export |
| `app/traffic_origin.py` | 268 | Section 8's seven canonical origins |
| `app/analytics_provenance.py` | 155 | per-request provenance, isolation-safe |
| `app/analytics_events.py` | 278 | canonical event vocabulary, dedup, honest funnel |
| `app/release_identity.py` | 196 | version, commit, catalog/knowledge/schema identity |
| `app/customer_intelligence.py` | 645 | Control Center aggregation |
| `app/quality_review.py` | 308 | human review store + separate automatic signals |
| `app/intelligence_alerts.py` | 310 | alerts with evidence and sample-size gates |
| `app/intelligence_export.py` | 219 | CSV/JSON with injection protection |
| `app/support_routing.py` | 571 | 11 support topics, 7-language escalation |
| `app/relevance_gate.py` | 468 | ingredient identity resolution (shadow) |
| `app/admin_control_center.html` | 1340 | the 14-section interface |

No new runtime dependency. `requirements.txt` is unchanged.

### New API

13 endpoints under `/admin/intelligence/*` — 12 READ, 1 OPERATIONS.
`/health` gains a `release` block.

### Analytics fields added

9 to `question_analytics.jsonl`, 3 to `events.jsonl`, all additive. Two
new files created lazily, neither required for the service to run.

### Customer-facing AI improvements

| Change | Evidence |
|---|---|
| Order cancellation / blocked account escalate honestly | was product_search with 0 products |
| Discount coupon FAQ reachable | was 5 iced teas |
| Company-purchase FAQ reachable | was 5 plastic menu boxes |
| Cash-on-delivery FAQ reachable | was product_search |
| Free-shipping `zdarma` spelling | was the courier list |
| Blocked account no longer gets the registration FAQ | an intermediate fix produced exactly that; suppressed |
| Recipe shopping measurement | 100 % → actual |

## 5. Stage status

| Stage | Status | Evidence |
|---|---|---|
| **V2.31a** Analytics Foundation | **COMPLETED** | ROOT-02/03/04/05/06 + BASELINE-01 all closed; 72 tests |
| **V2.31b** Control Center | **COMPLETED** | 14 sections, 13 endpoints, 180 tests; ROOT-01/07 closed |
| **V2.31c** FAQ & Support Routing | **COMPLETED** (routing) | 7 of 9 audit questions improved, 2 already correct and now locked; FAQ *content* gaps delivered as proposals |
| **V2.31d** Product & Ingredient Relevance | **PARTIAL** | gate implemented + 55 tests, **shadow mode**; enforcement withheld on measured evidence |
| **V2.31e** Recipe & Conversation Context | **PARTIAL** | V2.30 work verified working and untouched; 4 defects reproduced and reported; 1 fix reverted |
| **V2.31f** Smart Basket | **NOT_REQUIRED_ALREADY_IMPLEMENTED** | every Section 30-33 requirement verified present; tests green |
| **V2.31g** Demand & Knowledge Intelligence | **COMPLETED** | demand classification from catalog evidence; catalog parity reported |
| **V2.31h** Continuous Quality & Release Monitoring | **COMPLETED** | release identity + alerts with thresholds and sample gates |
| **V2.31i** Final Integration & Validation | **COMPLETED** | gates green, security reviewed, 15 documents |

No stage is BLOCKED. No stage is REGRESSION_DETECTED.

## 6. Commercial improvements

* **Improved customer support.** Five previously-mishandled support
  question classes now answer correctly or escalate honestly. Two of them
  (`doprava zadarmo` 25×, `Kde sa nachadza kamenna predajna?` 12×) were
  already correct and are now locked against regression.
* **Improved product recommendations.** No change to ranking. The
  measurable improvement is *reporting*: a retrieval failure is now
  distinguishable from an assortment gap, so merchandising effort can go
  where the evidence points.
* **Improved recipe shopping.** No behaviour change; a measurement
  correction that removes a false 100 % failure signal.
* **Improved basket optimization.** Verified intact, not modified.
* **Improved demand visibility.** Missing-product demand ranked by
  distinct customers, classified against catalog evidence, with a
  verified example: `kansui` — 0 products in the catalog,
  `EXACT_PRODUCT_NOT_FOUND`.

No financial or conversion improvement is claimed. None can be measured:
there is no verified purchase integration in this service.

## 7. Security and privacy

No unresolved critical findings.

* 13/13 new endpoints scoped; 401 unauthenticated, 403 on insufficient
  scope, 404 when admin auth is unconfigured — asserted per endpoint.
* Review writes require OPERATIONS, deliberately **not** PROMOTION: a
  review can never change what is live.
* Identity and secret absence asserted over the live response body:
  no `ip`, `client_key`, token, cookie, `system_prompt` or
  `analytics_salt`.
* CSV formula injection neutralised, verified end to end with a real
  injected customer message; export field denylist fails closed.
* Reviewer identity pseudonymous (salted hash, never the name).
* Provenance ContextVar unbinds in a `finally`, asserted including on
  exception.
* Customer text is only ever data. Nothing V2.31 adds can be driven by
  message content, and every state-changing endpoint requires a scope.
* Two accepted low-severity observations, both about the pre-existing
  unauthenticated `/health`, documented with reasoning.

## 8. Release readiness

* **Migration:** none. No database exists. Every schema change is an
  additive JSONL field; no record is rewritten, moved or deleted.
* **Backup:** volume tarball procedure documented.
* **Deployment:** no environment variable change required; every new
  variable has a safe default and `FOODLAND_DEPLOYMENT_ENV` is satisfied
  automatically by Railway's `RAILWAY_ENVIRONMENT_NAME`.
* **Rollback:** plain redeploy of the previous revision. Nothing to undo;
  old code ignores the new fields.
* **Post-deployment monitoring:** the clearest success signal is Release
  Monitoring showing a materially lower recipe no-result rate for
  `2.31.0` than for `pre_v2_31_unversioned`.

Full procedures: `V2_31_DATABASE_MIGRATION_AND_ROLLBACK.md`.

## 9. Known limitations

| Limitation | Documented in |
|---|---|
| Relevance gate observes, does not enforce | Product Relevance §4-5 |
| Context follow-ups work only for dishes with approved grounded quantities | Recipe & Basket §2 |
| `"Bez X."` still recommends the excluded product | Recipe & Basket §3 |
| Order cancellation / blocked account have no FAQ content | FAQ Routing §7 |
| No XLSX export | Dashboard Architecture §9 |
| No verified purchases, revenue or completed orders | everywhere they would appear |
| Evaluation fixture 305 products behind production | Customer Intelligence §4 |
| Historical records carry no provenance, language or version | surfaced as a UI banner |
| Conversation starts and context failures not instrumented | Data Dictionary §7 |
| `customer_audit.jsonl` lacks language / origin / version | Data Dictionary §3 |

## 10. Recommended next priorities

Ordered by evidence strength, not ambition.

1. **Approve the three FAQ records** (order cancellation, blocked
   account, B2B pricing). Highest value per unit of effort: the routing
   already works and waits only on business-confirmed content.
2. **Extend approved recipe quantities** to Hot Pot, Shoyu Ramen and Phở
   through the existing authoring pack. This is what makes serving-count
   and "what else do I need" follow-ups work for those dishes — the
   mechanism is already proven on Pad Thai.
3. **Refresh the evaluation catalog fixture** as a *new, versioned*
   snapshot alongside the existing one. 305 missing products make several
   audit cases unverifiable.
4. **Review the relevance-gate shadow log** after a period of production
   traffic, add spelling/alias resolution, and only then reconsider
   enforcement.
5. **Fix exclusion-only follow-ups** (`"Bez X."`) in the conversation
   layer, by re-filtering the active result set — not in the standalone
   query parser, which was measured as the wrong place.
6. **Add language, traffic origin and version to `customer_audit.jsonl`.**
   Additive, small, and removes the join dependency.
7. **Instrument `conversation_context_failure`.** Four context defects
   were found by hand here; they should be findable from traffic.

## 11. What this release deliberately did not do

* Did not push, deploy, or change production configuration.
* Did not delete, reset or rewrite any data.
* Did not modify `data/knowledge.json` or `data/products.json`.
* Did not execute protected holdout evaluations.
* Did not send a single chat request to production.
* Did not change ranking inputs or reset behavioural ranking.
* Did not publish inferred business information.
* Did not weaken a test to make a gate pass.
* Did not claim a financial or conversion improvement.
* Did not state which revision is deployed in production, because
  BASELINE-01 makes that unknowable.

---

## V2_31_PARTIAL_IMPLEMENTATION

Stages a, b, c, g, h and i are complete and verified. Stages d and e are
**partial by evidence-backed decision**: the ingredient relevance gate is
implemented, tested and shipping in shadow mode rather than enforcing,
and four conversation-context defects are reproduced and reported rather
than fixed — one of them with a candidate fix that was implemented,
measured and reverted.

Calling this release `READY_FOR_RELEASE` would require claiming d and e
are done. They are not, and the measurements that say so are in
`V2_31_PRODUCT_RELEVANCE_REPORT.md` §4 and
`V2_31_RECIPE_AND_BASKET_REPORT.md` §3.

Everything in it is nonetheless safe to deploy under separate
authorization: every gate is green, `recall@5` is bit-identical to
baseline, the diff removes 12 lines, there is no migration, and rollback
is a plain redeploy.
