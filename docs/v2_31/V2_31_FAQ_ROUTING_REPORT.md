# V2.31c — FAQ & Customer Support Routing Report

Status: **COMPLETED** for routing; FAQ *content* gaps are delivered as
proposals requiring human approval.

---

## 1. The defect, as measured

Probe: `app.evaluation.adapter.make_chat_fn()` — the same
`_chat_internal()` pipeline a customer request takes — against the local
2140-product fixture. No production traffic was generated.

### Before V2.31c

| Customer question (verbatim from the audit) | Intent | Products | What the customer got |
|---|---|---:|---|
| `Potrebujem stornovat objednavku` | product_search | 0 | "Nenašla som presný produkt." |
| `Storno objednavky` | product_search | 0 | "Nenašla som presný produkt." |
| `preco moj ucet blokovany` | product_search | 0 | "Nenašla som presný produkt." |
| `Zlavovy kod` | product_search | **5** | Peach iced tea, mango bubble tea, … |
| `dostanem lepsiu cenu na ico?` | product_search | **5** | Plastic menu boxes |
| `chcem objednat na dobierku` | product_search | 0 | "Našla som súvisiace informácie…" |
| `Kedy je doprava zdarma` | faq | 0 | **The delivery-METHODS answer** (couriers), not the free-shipping threshold |
| `doprava zadarmo` | faq | 0 | correct — the 49 € threshold |
| `Kde sa nachadza kamenna predajna?` | faq | 0 | correct — address + hours |

### After V2.31c

| Question | Intent | Products | What the customer gets |
|---|---|---:|---|
| `Potrebujem stornovat objednavku` | **faq** | 0 | Honest escalation naming the real support channel |
| `Storno objednavky` | **faq** | 0 | Same |
| `preco moj ucet blokovany` | **faq** | 0 | Honest escalation — **not** the registration FAQ |
| `Zlavovy kod` | **faq** | 0 | "Zľavový kupón môžete uplatniť v nákupnom košíku…" |
| `dostanem lepsiu cenu na ico?` | **faq** | 0 | "Áno. Pri objednávke uveďte obchodné meno, IČO, DIČ…" |
| `chcem objednat na dobierku` | **faq** | 0 | The cash-on-delivery answer |
| `Kedy je doprava zdarma` | **faq** | 0 | **The 49 € threshold** — same record as `doprava zadarmo` |
| `doprava zadarmo` | faq | 0 | unchanged (correct) |
| `Kde sa nachadza kamenna predajna?` | faq | 0 | unchanged (correct) |

Seven of nine improved; two were already correct and are now locked by
regression tests so this change cannot undo them.

## 2. Two distinct root causes, not one

Tracing each question showed the brief's single symptom ("support
questions were classified as product_search") had two different causes,
and fixing only one would have left the other.

### (a) Marker gap — the question never reached FAQ retrieval

`FAQ_INTENT_MARKERS` contained no `zlav`/`kupon`, no `ico`/`firm`, no
`ucet`/`blokovan` and no `dobierk`. Those questions therefore never
entered the FAQ branch at all — even though `data/knowledge.json`
genuinely contains the answers to three of them:

* *Kde zadám zľavový kupón?*
* *Môžem nakupovať na firmu?*
* *Aký je rozdiel medzi registráciou ako súkromná osoba a firma*
* *Doručujete tovar domov aj s dobierkou?*

Pure routing loss on questions Foodland can already answer correctly.

### (b) Fall-through gap — the question reached FAQ and found nothing

`Potrebujem stornovat objednavku` **did** satisfy `is_faq_intent()`
(`objednavku` contains the pre-existing `objednav` marker), so FAQ
retrieval ran. It found nothing, because the knowledge base has **zero**
records matching `storn` or `zruš`. The cascade then fell through every
remaining branch to product search and answered a support request with
"I did not find an exact product."

### (c) A third cause, found while fixing (b)

An intermediate version routed `preco moj ucet blokovany` to FAQ and got
back *"Nie, registrácia nie je povinná…"* — the registration FAQ, matched
purely on the shared token `ucet`. That is **worse** than the original
defect: a confident, fluent, irrelevant answer. The knowledge base has
zero blocked-account records, so any answer retrieval returns for that
topic is wrong by construction.

## 3. What was implemented

### `app/support_routing.py`

11 support topics with multilingual markers: order cancellation, order
tracking, blocked account, account access, registration, discount code,
B2B pricing, complaint, invoice, payment methods, human support, greeting.

### Routing changes (3 lines of integration, no new workflow)

1. `is_faq_intent()` is **widened** with `is_support_query()` — the
   existing FAQ gate, not a second routing path (Section 21: "Do not
   introduce competing intent systems unnecessarily").
2. For topics with **zero** knowledge-base records
   (`TOPICS_WITHOUT_GROUNDED_ANSWER` = order cancellation, blocked
   account), any retrieved FAQ answer is suppressed — it cannot be the
   right record.
3. A new escalation branch, in the same tier and shape as the existing
   `missing_composition` / `nutrition_data` / `product_dating` /
   `invoice_support` honesty branches, fires only when the topic concerns
   a specific customer's own order or account, which this service has no
   integration to read.

### Precise FAQ retrieval shortcuts

Added to `best_direct_faq_answer()` in the same narrow-conjunction style
as the existing shipping/tracking/COD shortcuts, and checked **before**
the generic token-overlap scoring that produced the wrong answers:

| Topic | Required question markers | Record extracted |
|---|---|---|
| discount code | `zlavovy` + `kupon` | *Kde zadám zľavový kupón?* |
| B2B pricing | `nakupovat` + `firmu`, else `registraciou` + `firma` | *Môžem nakupovať na firmu?* |
| account access / registration | `zaregistrovat` + `foodlande` | *Ako sa zaregistrovať na Foodlande?* |

Plus one spelling fix: the free-shipping shortcut required `zadarmo`, so
the near-identical `zdarma` spelling (5 occurrences in the audit) fell
through to the delivery-methods answer. `zdarma` and English `free` were
added to the same conjunction.

No FAQ text is duplicated into `app/main.py`; every shortcut extracts the
authoritative record from `data/knowledge.json` by its own question
markers.

## 4. Marker safety

Every marker was verified against `data/products.json` (normalized
title + description). A marker that matched product text would route
genuine product searches into support — the mirror image of the defect.

| Marker | Catalog hits | Decision |
|---|---:|---|
| `storn`, `blokovan`, `zablokov`, `dobierk`, `na ico`, `na firmu`, `zlavovy kod`, `zlavovy kupon`, … | **0** | accepted |
| `ico` (bare substring) | **55** (articokovy, …) | rejected — used as a **word** marker instead, 0 hits |
| `kod` (bare substring) | 7 | rejected — only the phrases `zlavovy kod` / `promo kod` |
| `rabatt` | 1 (agarabatti) | narrowed to `rabattcode` / `rabatt kod` |
| `velkoobchod` | 1 | narrowed to `velkoobchodne ceny` / `velkoobchodna cena` / `velkoobchodny cennik` |
| `skladovanie`, `chladnick` | 5, 1 | dropped — product-description vocabulary |

`tests/test_support_routing_v2_31c.py::TestMarkerBlastRadius` re-runs both
checks over the whole catalog automatically, so a future marker addition
cannot regress this by hand-waving.

## 5. Mixed intent is preserved

Section 21 requires legitimate mixed-intent questions to survive. The
first version of this fix did not, and the existing regression suite
caught it:

```
tests/test_faq_reachability_v2_26.py::test_bulk_company_product_question_not_swallowed
tests/test_related_subject_direct_guard_v2_24y.py::test_bulk_company_quantity_untouched
  "Chcem nakupovat ryzu na firmu, kolko kusov odporucate?"
  -> expected related_products, got faq
```

That is a genuine bulk product request that merely *mentions* a company.
Fixed with a product-request guard: the "soft" topics (B2B pricing,
payment methods, discount code), whose markers are ordinary content words,
stand down whenever the message also makes an unmistakable product request
(`odporuc…`, `kolko kusov`, `ake balenie`, `which product`, `what size`, …).
The "hard" topics do not: a message containing *stornovať objednávku* is a
support request whatever else it mentions.

Greetings are handled the same way. `ahoj` is a greeting; `ahoj, mate
ryzu?` is a product search. `is_greeting_only()` requires every token to
be a greeting or filler, and the greeting topic never widens the FAQ gate
at all (there is no greeting record to retrieve).

## 6. Escalation answers

Seven storefront languages (SK, CZ, DE, EN, PL, HU, VI), friendly and
personal, no technical references to AI.

They are grounded, not invented. The only contact that appears is
`eshop@foodland.sk` — the business-owner-confirmed channel already used by
`missing_composition_answer()` and `invoice_support_answer()`. An earlier
draft used a plausible-looking `info@foodland.sk`; that address appears
nowhere in Foodland's own data and was **removed as a fabricated business
fact**. `tests/test_support_routing_v2_31c.py` asserts it can never come
back, and separately asserts that no escalation text contains a currency
amount, a percentage, or a "within N hours/days" deadline.

The escalations never claim to have inspected an order or account; each
says plainly that it cannot see them.

## 7. FAQ content gaps — PROPOSALS, awaiting human approval

Section 22 forbids inventing business facts and Section 37 requires
approval before publishing inferred business information. These are
therefore written here as proposals and are **not** in
`data/knowledge.json`.

All 78 existing records carry `FAQ_status: source_backed` and a
`FAQ_checked_at` date; any addition should follow the same discipline.

### GAP-1 — Order cancellation (`storn`, `zruš`: 0 records)

Observed as a real customer need twice in the audit sample.

> **Proposed question:** Môžem zrušiť objednávku?
> **Proposed answer — REQUIRES BUSINESS CONFIRMATION of every factual
> element:** up to which point an order can be cancelled (before
> dispatch? within N hours?), how a customer requests it, and what
> happens to a payment already made.

Until approved, the escalation answer covers this honestly.

### GAP-2 — Blocked / deactivated account (`blokov`: 0 records)

> **Proposed question:** Prečo je môj účet zablokovaný?
> **REQUIRES BUSINESS CONFIRMATION:** the reasons an account can be
> blocked and the unblocking procedure.

### GAP-3 — Wholesale / B2B pricing (`veľkoobchod`: 0 records)

The existing records confirm a company *can* buy and how to register, but
say nothing about whether B2B pricing differs — which is what
`dostanem lepsiu cenu na ico?` actually asked. The current answer is
correct as far as it goes and invents nothing, which is the right
behaviour until the business answers the pricing question.

> **REQUIRES BUSINESS CONFIRMATION:** whether a VAT-registered company
> receives different pricing, and any minimum order value.

### GAP-4 — Multilingual coverage

Every FAQ record carries SK/CZ/AT/EN/PL/HU/VI language flags, but the
question and answer text is Slovak. Whether the other six storefronts
serve translated FAQ content is **not determinable from this repository**
and is listed as an open question rather than assumed either way.

## 8. Tests

`tests/test_support_routing_v2_31c.py` — 61 tests:

* 19 topic-detection cases including DE/PL/HU/VI/EN forms;
* 8 negative cases (product and recipe questions must not be support);
* accent, case and punctuation tolerance;
* 6 mixed-intent cases, including the two the first version broke;
* automated blast-radius verification over the whole catalog;
* escalation coverage for all 7 languages + the fabrication guards;
* 9 end-to-end cases, each carrying its measured pre-fix behaviour in the
  docstring;
* 4 "support routing must not cost product recall" cases.

## 9. Limitations

* `chcem objednat na dobierku` now routes to FAQ, but the answer is the
  general delivery/COD record. A customer saying "I want to order COD"
  arguably wants to know it is possible, which that record does say.
* Order tracking, complaints and invoices escalate rather than answer
  specifically, because no order integration exists. That is a capability
  limit, not a routing one.
* Topic detection is marker-based, consistent with the rest of this
  codebase. It will miss phrasings nobody has written yet. The Control
  Center's **FAQ → support routing misses** table exists precisely to
  surface those from real traffic.
