# V2.31e / V2.31f — Recipe Shopping, Conversation Context & Basket Report

Status: **PARTIAL.** The V2.30 recipe work was verified present and
working and was **not modified**. Four context defects were reproduced;
one candidate fix was implemented, measured as neither necessary nor
sufficient, and reverted rather than shipped.

---

## 1. What was verified working and left alone (Section 46)

Probe: real multi-turn conversations through `app.main.chat()` against the
local fixture.

### V2.30c — Grounded recipe scaling: WORKING

```
turn 0  "Chcem robit Pad Thai pre 6. Co potrebujem?"
        -> recipe_to_products, RECIPE_SHOPPING, 5 products,
           recipe_shopping_plan present, requested_servings = 6

turn 1  "Co este potrebujem?"
        -> recipe_to_products, plan preserved, requested_servings = 6
           "Na Vegánske Pad Thai pre 6 porcií ešte potrebujete: ..."

turn 2  "A pre 10 ludi?"
        -> recipe_to_products, plan RESCALED, requested_servings = 10
           "Na Vegánske Pad Thai pre 10 porcií ešte potrebujete: ..."
```

Two of the Section 29 follow-ups — *"Co este potrebujem?"* and *"A pre 10
ludi?"* — work correctly today, including the serving rescale. No change
was made.

### Verified present by test and by commit history

| Item | Evidence |
|---|---|
| V2.30c Grounded Recipe Scaling | `tests/test_grounded_recipe_scaling_v2_30c.py`, passing |
| V2.30e Sushi package-count sizing | `tests/test_package_fit_v2_30e.py`, passing |
| V2.30k Bulk-pack over-recommendation fix | `tests/test_package_value_v2_30k.py`, passing |
| Cheapest covering package | HEAD commit `9c8d68b` |
| Recipe quantity/package_count in chat JSON | commits `7545d8b` → `aabdc2f` |
| Servings parser (SK + EN) | `tests/test_servings_parser_v2_28c.py`, `ae9e2fe` |
| Basket completion | `tests/test_basket_completion_v2_14e.py`, passing |
| Shopping-list budget interaction | `tests/test_shopping_list_budget_interaction_v2_27j.py`, passing |

All of these remain green in the V2.31 run. **Nothing in V2.31 modifies
the recipe, package-sizing or basket code.**

## 2. Context defects reproduced (Section 29)

| # | Conversation | Observed | Verdict |
|---|---|---|---|
| C1 | Pad Thai plan → `"A lacnejsiu alternativu?"` | `replacement_products`, **0 products**, generic knowledge answer; plan lost | INCOMPLETE |
| C2 | Sushi list → `"Mam doma ryzu."` | `product_search`, 5 products (mirin, …); "already owned" not applied | WRONG_INTENT |
| C3 | Sushi list → `"Chcem iba tie potrebne."` | `product_search`, 8 unrelated products; plan lost | WRONG_INTENT |
| C4 | Shoyu ramen list → `"Bez rybacej omacky."` | `related_products` for subject `rybacia_omacka` — **recommends fish sauce**, the thing excluded | **WRONG_PRODUCT** |
| C5 | Hot pot list → `"A pre 4 ludi?"` | `product_search`, soy sauce; servings follow-up lost | WRONG_INTENT |
| C6 | Pho list → `"Ake rezance mam pouzit?"` | instant-noodle category; phở needs flat rice noodles (bánh phở) | PARTIALLY_CORRECT |

### The structural cause of C5 (and most of C1/C3)

The serving-rescale follow-up works for Pad Thai and fails for hot pot and
ramen because **context survives only when a grounded recipe plan
exists**. Pad Thai has an approved grounded quantity mapping; hot pot,
shoyu ramen and phở route to `related_products` / `basket_completion`
instead, which carry no plan for a follow-up to rescale.

So this is not a context-preservation bug in the follow-up resolver. It is
a consequence of how few dishes have approved grounded quantities. The
right fix is editorial — extend the approved recipe-quantity data using
the existing `docs/recipe-quantity-authoring-guide-v2.30b1.md` pipeline —
not a code change that fabricates quantities. Section 28 is explicit:
*"Never fabricate approved recipe quantities."*

**Recommendation:** treat dish coverage as approved-data work, run through
the existing authoring and approval pack, with Hot Pot, Shoyu Ramen and
Phở as the first candidates on the evidence of this audit.

## 3. C4 — a fix was implemented, measured, and reverted

C4 is the most commercially harmful of the six: the assistant recommends
exactly the product the customer just excluded.

```
"Bez rybacej omacky."      -> Rybacia omáčka Premium MEGACHEF 200ml, ...
"Chcem omacku bez rybacej" -> Rybacia omáčka SQUID BRAND 4500ml,
                              Rybacia omáčka TIPAROS 720 ml,
                              Rybacia omáčka Premium MEGACHEF 200ml
"Nechcem rybaciu omacku."  -> 0 products   (already correct)
```

The cause is one missing marker: `_EXCLUSION_MARKERS` in
`app/query_constraints.py` contains `nechcem ` but not `bez `.

### Attempt 1 — suppression only

Added `bez ` to a suppression-only marker set consulted by
`related_subject_suppression_span()`, deliberately not by the
retrieval-side exclusion parser, to keep the blast radius minimal.

**Result: insufficient.** The intent label changed from
`related_products` to `product_search`, but retrieval still matched
"rybacej omacky" lexically and fish sauce stayed at the top. The customer
experience was unchanged.

### Attempt 2 — full exclusion marker

Promoted `bez ` to a real `_EXCLUSION_MARKERS` entry so it reaches
`parse_structured_query()` and retrieval filtering. Dietary phrases were
confirmed safe by the existing fail-open contract:
`sojova omacka bez lepku` still returned soy sauces, `bezlepkova sojova
omacka` was untouched (the trailing space keeps one-word adjectives out).

**Result: still insufficient.** Fish sauce remained the top result. The
reason is structural: once the only subject in the query is excluded, the
structured query has **no positive constraint left**, so retrieval falls
back to a legacy lexical search over the raw message — which matches the
excluded words.

### Decision: reverted

`app/query_constraints.py` is **unmodified** in this release
(`git checkout -- app/query_constraints.py`, verified).

Shipping attempt 2 would have changed exclusion semantics across all of
structured retrieval — a real blast radius — while delivering no
improvement to the customer-visible behaviour it was meant to fix.
Section 49.B asks for minimal, robust changes; Section 53 forbids
concealing unresolved issues. Reverting and reporting is the correct
outcome, and the measurement above is the evidence.

**Recommendation for a future sprint:** `"Bez X."` as a standalone turn is
an exclusion with no positive subject, which is only meaningful as a
*follow-up refining the previous result set*. The fix belongs in the
conversation layer — re-filter the active shopping list / result set by the
exclusion — not in the standalone query parser. A standalone
exclusion-only message with no active context should ask a clarifying
question, not search.

## 4. Section 30-33 — basket, package sizing, cost: verified, not changed

| Requirement | State |
|---|---|
| Recipe basket completion | present (`app/basket_completion.py`, `app/recipe_shopping.py`) |
| Required vs optional products | present — plan ingredients carry `status`, `missing_required_count` |
| Missing-ingredient detection | present (`missing_ingredients_for_subject`) |
| Duplicate-product avoidance | present — cross-sell excludes primary-match ids |
| Appropriate package counts | present (V2.30e/f/k) and verified by test |
| Customer-owned ingredients | present as a mechanism; **C2 shows it does not fire from a follow-up** |
| Budget-aware alternatives | present (V2.27e/j absolute-EUR constraint, Option A: omit, never substitute) |
| No automatic order submission | confirmed — no order API exists anywhere in the codebase |
| Household vs gastro packaging | present (V2.30k bulk-pack fix) |
| Partial vs complete totals | present — the plan distinguishes resolved from unresolved rows |

Section 32's "verified complete total only when all necessary values are
available" is satisfied by construction: a plan with
`missing_required_count > 0` is reported as `PARTIALLY_RESOLVED`, and the
Control Center's Recipe Intelligence section reports the resolution-state
split.

Section 33 cross-sell relevance is governed by `app/cross_sell.py`, whose
existing tests (`tests/test_cross_sell.py`,
`tests/test_cross_sell_ranking_isolation.py`) remain green.

## 5. What V2.31 contributed here

No behaviour change — one **measurement** fix and one surface:

1. **ROOT-05** (in V2.31a): recipe shopping turns no longer record
   `matches_count=0`. Before this, every successful recipe shopping turn
   was counted as a no-result, which is why the audit showed 31
   no-results out of 31 recipe_to_products questions. Recipe quality was
   being reported as catastrophic when the workflow was in fact working.
2. **Recipe Intelligence** in the Control Center: per-dish question
   counts, per-dish no-result rates with denominators, and the
   `FULLY_RESOLVED` / `PARTIALLY_RESOLVED` split from
   `recommendation_decisions.jsonl`. The section carries an explicit note
   that any window reaching back before V2.31a has inflated rates for the
   ROOT-05 reason.

## 6. Status summary

| Section | Status |
|---|---|
| 27 Recipe workflow | NOT_REQUIRED_ALREADY_IMPLEMENTED for dishes with approved quantities; **PARTIAL** coverage across the 12 named dishes |
| 28 Ingredient list quality | NOT_REQUIRED_ALREADY_IMPLEMENTED (V2.30c/e/k verified) |
| 29 Conversation context | **PARTIAL** — 2 of 8 named follow-ups verified working, 4 defects reproduced and reported, 2 untested |
| 30 Intelligent basket | NOT_REQUIRED_ALREADY_IMPLEMENTED |
| 31 Package-size optimization | NOT_REQUIRED_ALREADY_IMPLEMENTED (V2.30e/k preserved, tests green) |
| 32 Basket cost calculation | NOT_REQUIRED_ALREADY_IMPLEMENTED |
| 33 Cross-sell optimization | NOT_REQUIRED_ALREADY_IMPLEMENTED |
