# V2.31 Customer Intelligence Report

What the December 2026 production audit's numbers actually mean, what can
now be measured, and what still cannot.

---

## 1. The audit's figures, re-read

The observed dashboard aggregates were:

| Metric | Observed |
|---|---:|
| Total questions | 387 |
| Unique clients | 176 |
| Sessions | 246 |
| Questions without results | 55 |
| No-result rate | 14.2 % |
| Unknown intent | 0 |
| Backend errors | 0 |

### These are not customer-only metrics, and now we know why

`question_analytics.jsonl` — the stream every one of those figures is
computed from — carried **no provenance field at all** before V2.31a
(ROOT-04). Real customers could not be separated from ADMIN_TEST,
evaluation or smoke traffic at the schema level. The audit's own caveat is
confirmed, at the source.

`log_question()` was in practice only *called* for CUSTOMER traffic, but
nothing in a stored record proves that, and a future caller could have
changed it silently. Under V2.31's rule, every pre-V2.31 row classifies as
`UNKNOWN_ORIGIN` — never as a customer.

### The no-result rate is overstated

`app/workflow_executor.py` logged a **hardcoded `matches_count=0`** for the
recipe shopping workflow in both its primary and its follow-up branch
(ROOT-05), while `is_no_result_event()` counts any `recipe_to_products`
record with `matches_count == 0` as a no-result.

Every recipe shopping turn was therefore recorded as a customer-facing
failure regardless of how many products it recommended. That is exactly
why the audit shows **31 no-results out of exactly 31 recipe_to_products
questions — 100 %**, a figure that is implausible on its face.

Verified: *"Chcem robit Pad Thai pre 6. Co potrebujem?"* returns
`recipe_to_products` with **5 products** and a complete shopping-list
answer, while the analytics record for that same turn said
`matches_count: 0`.

So of the 55 no-results, **at least 31 were recording artifacts**:

| Reading | No-results | Rate on 387 |
|---|---:|---:|
| As reported | 55 | 14.2 % |
| Excluding the 31 recipe artifacts | 24 | **6.2 %** |

6.2 % is an *upper* bound on the corrected rate for that window, not a
measurement — some of the remaining 24 product_search no-results may be
genuine, and the window's provenance is still unknown. The point is that
the headline figure was materially wrong in a direction that made recipe
shopping look broken when it was working.

### What the other figures are worth

| Figure | Reliability after V2.31 analysis |
|---|---|
| 387 questions | Raw count. Trustworthy as *raw*, not as customer-only. |
| 176 unique clients | Salted-hash count. Includes any test traffic in the window. |
| 246 sessions | Same caveat. "Conversations" are session-derived; no conversation event exists. |
| 55 no-results / 14.2 % | **Overstated** — at least 31 are ROOT-05 artifacts. |
| 0 unknown intent | Plausible: the cascade's fallback is `product_search`, not `unknown`, so a misrouted question appears as a *product search with no results*, not as unknown intent. That is why ROOT-08's support questions were invisible in this table. |
| 0 backend errors | Trustworthy. `backend_errors.jsonl` is independent of the question stream. |

The "0 unknown intent" figure deserves emphasis: it looks like a clean
bill of health and is actually a blind spot. Four support questions in the
same window were answered with iced teas and plastic menu boxes, and every
one of them was recorded as `product_search`.

### Commerce events

| Event | Observed | Reading |
|---|---:|---|
| search_submit | 357 | vs 387 questions - the widget does not fire one per question |
| impression | 216 | |
| click | 60 | observed click rate 60/216 = 27.8 % — **with** its denominator, which the old dashboard never showed |
| add_to_cart_attempt | 36 | |
| add_to_cart_confirmed | 35 | 97 % of attempts confirmed |
| feedback | 11 | |

None of these is a purchase. There is **no order, payment or fulfilment
integration anywhere in this codebase**, so completed orders and revenue
cannot be observed and are reported as unavailable, never as zero. The
legacy `conversion` event is mapped to `conversion_signal_unverified` and
excluded from every purchase metric.

Also: none of these counts was deduplicated before V2.31. `event_id` had
been stored since V2.15d and used for nothing, so a retried or
double-fired widget event inflated them. The Control Center now reports
`duplicates_removed` alongside the funnel.

## 2. What can now be measured that could not be

| Question an operator can now answer | How |
|---|---|
| "Which of these questions came from a real customer?" | `traffic_origin` on every new record; `view=customer` by default |
| "What did the assistant actually say to this customer?" | Conversation Explorer, joined on `interaction_id` |
| "Is this number reliable?" | `provenance.customer_only_reliable` + the banner |
| "Which code version answered this?" | `app_version` / `git_commit` / `catalog_version` per record |
| "What was this period, exactly?" | the `window` block echoed in every response |
| "Did two sections use the same period?" | structurally guaranteed - one resolver |
| "Is this product genuinely missing, or did search fail?" | Product Demand classification, from direct catalog evidence |
| "Which support questions are being misrouted?" | FAQ → support routing misses |
| "How many duplicate events inflated this?" | `duplicates_removed` |
| "Which languages have no coverage at all?" | Multilingual, all seven listed even at zero volume |

## 3. Historical ranking contamination — assessed, not reset

Section 8 asks for an assessment; Section 19 forbids resetting ranking
data without explicit authorization. Both were honoured.

**Finding.** `app/behavioral.py` reads `events.jsonl`, which has carried
`execution_context` since V2.15d.3. Records written *before* that sprint
have `execution_context: null`, and `log_event()`'s own
`learning_eligible` default treats a missing context as CUSTOMER
(`learning_eligible: True`). So pre-V2.15d.3 events are counted as
customer behaviour by the ranking inputs.

**Scope.** Bounded. The contamination can only come from ADMIN_TEST or
synthetic events written before V2.15d.3 — and before that sprint,
`/events` had no non-customer path at all, which is precisely the
reasoning recorded in `log_event()`'s own comment. So the realistic
contamination is small.

**Action taken.** None to the ranking inputs. `learning_eligible` is
untouched, `app/behavioral.py` reads exactly the records it read before,
and no historical data was deleted or rewritten. V2.31 adds
`traffic_origin` to *new* events and reports the origin breakdown in the
Control Center so the size of the uncertainty is visible.

**Recommendation.** If a future sprint wants customer-only behavioural
ranking, the safe mechanism already exists: filter on
`traffic_origin ∈ CONFIRMED_CUSTOMER_ORIGINS` for records that have it and
decide explicitly what to do with the pre-V2.15d.3 tail. That is a
ranking decision requiring authorization, not an analytics change.

## 4. Catalog snapshot parity (Section 39, confirms V2.30l)

| Catalog | Products | Source |
|---|---:|---|
| Production live feed | **2445** | Google Merchant feed, refreshed every 180 min |
| `data/products.json` evaluation fixture | **2140** | snapshot, mtime 2026-08-14 |

Delta **305 products**; the fixture covers 87.5 % of the live assortment.
Fixture sha256 (first 16): `c2881106d6efc60e`, 1 969 807 bytes.
`data/knowledge.json` carries matching 2140-row `Alternatives`/`CrossSell`
sections, so the fixture is internally consistent — it is simply four
months old.

Reported, **not** overwritten. Section 39 is explicit: never overwrite a
historical evaluation catalog with a current production snapshot, because
that destroys reproducible regression evaluation. `/health` now exposes
`release.catalog.version` so production and fixture identities can be
compared at a glance without touching either.

Consequence recorded throughout this release: **a local probe that finds
no product cannot by itself prove a production catalog gap.** Every
product-level finding states which catalog it was verified against.

## 5. Customer needs observed in the audit — what each resolves to now

| Question | Count | Resolution |
|---|---:|---|
| `doprava zadarmo` | 25 | FAQ, 49 € threshold — already correct |
| `Kedy je doprava zdarma` | 5 | **fixed** — was the courier list, now the threshold |
| `Kde sa nachadza kamenna predajna?` | 12 | FAQ, address + hours — already correct |
| `Zľavový kód` | 9 | **fixed** — was iced teas, now the coupon FAQ |
| `dostanem lepsiu cenu na ico?` | 2 | **fixed** — was menu boxes, now the company-purchase FAQ |
| `Potrebujem stornovať objednávku` / `Storno objednávky` | — | **fixed** — honest escalation; FAQ content proposed for approval |
| `chcem objednať na dobierku` | — | **fixed** — now reaches the COD FAQ |
| `preco moj ucet blokovany` | — | **fixed** — honest escalation, no longer the registration FAQ |
| `Ake suroviny na sushi predavate?` | — | already correct — shopping list, 6 products |
| `Chcem robit Pad Thai pre 6. Co potrebujem?` | — | already correct — plan for 6 servings |
| `Co este potrebujem?` | — | already correct — context preserved |
| `Hot pot` | — | already correct as a product search |
| `Edamame` | — | already correct |
| `Mate koji ryzu?` | — | **measured, shadow-logged, not changed** (see relevance report) |
| `Mate kansui?` | — | correctly empty; genuine assortment gap |
| `Ktore rezance su vhodne na bumbo nambo` | — | PARTIALLY_CORRECT — recipe-knowledge mapping gap |
| `Chcem volaco pre pescatarianov` | — | 0 products; no pescatarian facet exists |
| `kolko kusov je v kartone rezancov than thuy` | — | right family, question unanswered; no case-pack field |
| `Teriyaki omacka bezlepkova LEE KUM KEE 368 g` | — | UNVERIFIABLE locally (catalog parity) |

The shoyu-ramen substitution thread (*"nemyslim si, ze je to vhodna
nahrada"*) could **not** be investigated: the historical recommended
products were never recorded, and Section 11 forbids reconstructing them.
It remains permanently unavailable. The Conversation Explorer exists so
the next such case is answerable.

## 6. What still cannot be measured

| Gap | Why |
|---|---|
| Verified purchases, revenue, completed orders | no order/payment/fulfilment integration exists |
| Answer accuracy, recommendation accuracy | only from human review; no automatic check can produce it |
| Conversation starts as a discrete event | not instrumented; derived from `session_id` |
| Context-preservation failures as an event | not instrumented; reproduced manually instead |
| Price/availability at recommendation time | `customer_audit` records a price snapshot per product, but not its provenance |
| Language on historical records | pre-V2.31 rows have none; shown as `unknown`, not folded into Slovak |
| Whether the non-SK storefronts serve translated FAQ text | not determinable from this repository |
