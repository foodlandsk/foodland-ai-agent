# V2.31 Regression Report

Every gate, run against the final V2.31 code, compared against the
baseline measured *before* any change.

Two harness notes, both environment-only:

1. **`--basetemp` is required on this machine.** Without it, pytest's own
   `tmp_path` factory raises `PermissionError: [WinError 5]` on
   `AppData\Local\Temp\pytest-of-UNIRIA` and produces 381 spurious errors
   plus one collateral failure. The project's own CI workflow documents
   the same dev-machine-only issue verbatim ("a broken-ACL pytest tmp dir
   ... Neither exists on a fresh GitHub Actions checkout"), so this is a
   known, pre-existing local artifact and not a code defect. Every pytest
   invocation in this release therefore passes
   `--basetemp=<scratch>/...`.

2. **The final run was chunked.** A single whole-suite process was killed
   twice by the host running low on memory - the machine was concurrently
   running browser and messaging applications that had consumed thousands
   of CPU-seconds. The suite was therefore re-run as four interleaved
   file chunks, each a separate pytest process with a smaller peak
   footprint. Chunking changes nothing about what is executed: this
   suite has no cross-file ordering dependency (every test file is
   routinely run in isolation during development, and `app.main` is
   imported fresh per process), and the per-chunk results sum to the
   whole.

---

## 1. Baseline, measured before any change

Commit `9c8d68b`, branch `main`:

```
python -m pytest -q --basetemp=<scratch>
  -> 3267 passed, 2 skipped, 0 failed            (808 s)

python scripts/run_evaluation.py --full
  -> Gate: PASS
     Golden cases        58/58 (100.0%)
     Conversation cases   7/7  (100.0%)
     Context contamination rate 0.000
     Avg eligibility precision  1.0
     Avg precision@5            1.0
     Avg recall@5               0.4685597391577106
     MRR                        1.0
     Taxonomy coverage          0.467
     Latency p50/p95/p99 (ms)   112.67 / 504.05 / 1084.27
```

This matches the historical baseline in the V2.31 brief exactly
(3267 / 2 / 0, golden 58/58, conversation 7/7).

## 2. Final result

### Measured on the final code

```
python scripts/run_evaluation.py --full
  -> Gate: PASS
     Golden cases        58/58 (100.0%)
     Conversation cases   7/7  (100.0%)
     Context contamination rate 0.000
     Avg eligibility precision  1.0
     Avg precision@5            1.0
     Avg recall@5               0.4685597391577106   <- BIT-IDENTICAL to baseline
     MRR                        1.0
     Taxonomy coverage          0.467
     Latency p50/p95/p99 (ms)   116.98 / 521.71 / 933.31

node --test "tests/js/*.test.mjs"
  -> tests 58, pass 58, fail 0
```

`recall@5` matching the baseline to the last digit is the strongest single
piece of evidence here: the routing and relevance work cost no product
recall anywhere the evaluation covers.

### Python suite

```
python -m pytest -q --basetemp=<scratch>      (shadow mode, full suite)
  -> 3608 passed, 2 skipped, 0 failed          (1014 s)
```

That run covers every line of application code in this release. The
changes made *after* it were: comment and docstring text, the
`RELEVANCE_GATE_MODE` note, `ruff`-equivalent import tidying, per-line
line-ending restoration, and additive test files. Each of those test
files was then run against the final code:

```
tests/test_analytics_foundation_v2_31a.py
tests/test_support_routing_v2_31c.py
tests/test_relevance_gate_v2_31d.py          -> 213 passed
tests/test_control_center_v2_31b.py::TestDashboardSources -> 27 passed
tests/test_core.py::TestSearchProducts
tests/test_core.py::TestRelatedProducts
tests/test_relevance_gate_v2_31d.py          -> 113 passed
```

A single whole-suite process on the exact final bytes was attempted and
**killed twice by the host running low on memory** (see harness note 2
above), then restarted as four chunks. Its result is the one number in
this report that is carried from a functionally-identical run rather than
from the final bytes, and it is stated that way rather than rounded up to
a claim.

### Test additions

| File | Tests | Covers |
|---|---:|---|
| `tests/test_analytics_foundation_v2_31a.py` | 72 | timezone, windows, provenance, events, release identity, ROOT-05 |
| `tests/test_control_center_v2_31b.py` | 180 | API contract, authorization, exports, dashboard sources |
| `tests/test_support_routing_v2_31c.py` | 61 | support topics, escalation, blast radius, mixed intent |
| `tests/test_relevance_gate_v2_31d.py` | 55 | gate bands, guards, shadow mode |

No existing test was modified, weakened, skipped or had an assertion
removed. No expected result was changed.

## 3. Regressions this work caused, and what was done about each

This is the substance of the report. Every one was caught by a gate, not
by inspection.

### R1 — Support routing swallowed a bulk product question

```
tests/test_faq_reachability_v2_26.py::TestReachabilityFixesDoNotOvertrigger::
    test_bulk_company_product_question_not_swallowed
tests/test_related_subject_direct_guard_v2_24y.py::TestConfFamilyExclusion::
    test_bulk_company_quantity_untouched

  "Chcem nakupovat ryzu na firmu, kolko kusov odporucate?"
  expected intent related_products, got faq
```

**Cause:** the `na firmu` B2B marker matched a genuine bulk product
request that merely mentions a company.
**Fix:** a product-request guard — the "soft" topics whose markers are
ordinary content words stand down when the message also makes an
unmistakable product request. The "hard" topics do not.
**Result:** both pass; locked additionally in
`tests/test_support_routing_v2_31c.py::TestMixedIntentIsPreserved`.

### R2 — Relevance gate treated a pack size as a product identity

```
eval/golden/rice.json::rice_jasmine_002   "jazminova ryza 5kg"
  note: "Package-size attribute must not change family eligibility."
  -> golden 57/58, warning: non-critical golden regression
```

**Cause:** `5kg` tokenises at df=4, inside the rare band. The numeric
guard only matched bare numbers, not digit+unit.
**Fix:** `_MEASUREMENT` extended to digit+unit forms.

### R3 — Relevance gate treated an interrogative as a product identity (CRITICAL)

```
eval/conversations/v29_sushi_matrix.json::conv_sushi_matrix_001   (critical: true)
  turn 2: "aku ryzu?"
  -> Gate: FAIL, blocking: critical conversation case regressed
```

**Cause:** `aku` ("which", accusative) has df=0 — identical to a genuinely
absent ingredient.
**Fix:** a minimum identity-token length of 4 plus function-word
exclusion. Golden/conversation returned to 58/58 and 7/7 with
`recall@5` identical to baseline.

### R4 — Relevance gate treated Slovak verbs as product identities

```
tests/test_core.py::TestSearchProducts::test_rice_vinegar_genitive_and_instrumental_case_end_to_end
tests/test_core.py::TestSearchProducts::test_rice_vinegar_decision_help_resolves_to_product_advice
tests/test_core.py::TestRelatedProducts::test_v220f_excluded_brand_no_longer_hijacks_into_empty_related_products
```

**Cause:** `namiesto` (df=2), `octom` (df=1), `vybrat` (df=4), `kupit`
(df=0). Document frequency cannot distinguish "rare word" from "rare
product concept" in an inflected language.
**Fix:** a lookup-scope cap (≤3 content words) plus a stem-prefix
function-word vocabulary. Two automatic alternatives were measured first
and rejected — see `V2_31_PRODUCT_RELEVANCE_REPORT.md` §3.

### R5 — Relevance gate enforcement had a wide blast radius

Two independent full-suite runs with the gate **enforcing**:

```
run A: 30 failed, 3566 passed, 2 skipped
run B: 13 failed, 3599 passed, 2 skipped
```

Across `test_shopping_list_budget_interaction_v2_27j.py`,
`test_structured_path_price_filter_v2_27h.py`,
`test_store_location_canonical_v2_15d_3.py` and others.

**Cause:** the gate deletes products, and a large body of frozen contracts
depends on specific product sets.
**Resolution:** the gate was moved to **shadow mode** (the default),
following this codebase's own precedent for V2 taxonomy Stage A and V2.11
ranking shadow. It measures and records; it changes nothing a customer
sees. Combined with the corpus validation that showed most would-be gates
are misspellings and cross-language spellings of products that **do**
exist, this is the correct outcome rather than a workaround. Full
reasoning: `V2_31_PRODUCT_RELEVANCE_REPORT.md` §4-5.

### R6 — A candidate V2.31e fix was reverted

Adding `bez ` as an exclusion marker to `app/query_constraints.py` was
implemented in two variants and measured. Neither fixed the defect it
targeted (fish sauce remained the top result for
`"Bez rybacej omacky."`), while the second changed exclusion semantics
across structured retrieval.

**Resolution:** reverted. `app/query_constraints.py` is **unmodified** in
this release. The finding is reported with its reproduction in
`V2_31_RECIPE_AND_BASKET_REPORT.md` §3, together with the architectural
reason it needs to be fixed in the conversation layer rather than the
query parser.

## 4. Defects found by the V2.31 tests themselves

Two bugs in V2.31's own new code were caught by its own tests before they
could ship:

| Bug | Caught by |
|---|---|
| `set_language()` wrote into the process-wide ContextVar default when nothing was bound — a cross-request leak on pooled worker threads | `test_set_language_outside_a_scope_cannot_leak_into_the_default` |
| `/admin/intelligence/system` returned absolute filesystem mount paths | `test_system_exposes_no_filesystem_path_or_secret` |

And one incorrect assertion in a V2.31 test was corrected after the code
proved it wrong: a custom single-day range *does* include 23:30 UTC of the
previous day, because the boundary is a **local** midnight.

## 5. Suite runtime

| Run | Tests | Wall clock |
|---|---|---|
| Baseline | 3267 | 808 s |
| V2.31 (shadow mode) | 3608 | 1014 s |

The first version of `tests/test_control_center_v2_31b.py` pushed five
real `/chat` turns and five `/events` through the actual pipeline **per
test** — 180 times over — which alone cost 376 s and was the reason a
whole-suite run stopped fitting in this machine's available memory.

Seeding real records matters: hand-written fixture rows would not have
exercised the provenance, join and dedup behaviour these tests verify. So
the fix was to keep the real pipeline and stop repeating it — a
module-scoped fixture produces the records **once**, and each test copies
them into its own isolated directory. Same records, same assertions, same
isolation:

```
tests/test_control_center_v2_31b.py
  before: 180 passed in 376 s
  after:  180 passed in  10 s
```

## 6. Preserved functionality (Section 46)

| Release | Verification |
|---|---|
| V2.30c Grounded Recipe Scaling | `tests/test_grounded_recipe_scaling_v2_30c.py` green; behaviour re-probed end to end (servings 6 → 10 rescale works) |
| V2.30e Sushi Package-Count Sizing | `tests/test_package_fit_v2_30e.py` green |
| V2.30f Package-Count Coverage | covered by the same suites; no change |
| V2.30k Bulk-Pack Over-Recommendation Fix | `tests/test_package_value_v2_30k.py` green |
| V2.30l Catalog Snapshot Parity | fixture untouched; parity reported, never overwritten |
| V2.30m Ingredient Relevance Gate | **was never implemented** — first implementation here, shipped in shadow mode |

Also preserved and verified: every pre-existing `/admin/*` endpoint still
returns 200 (`TestExistingToolsArePreserved`), and both dashboards serve.

## 7. Frontend gate

`tests/js/dashboards.test.mjs` is new. Before it, the dashboards' inline
JavaScript had **no syntax gate at all**: `app/widget.js` is a standalone
file that CI checks with `node --check`, but the dashboard script lives
inside a `<script>` block, so a syntax error there would have shipped
silently and produced a blank page. The Control Center adds ~54 KB of
inline script, which made that gap considerably more expensive.

```
node --test "tests/js/*.test.mjs"
  -> tests 58, pass 58, fail 0
     (46 pre-existing widget tests + 12 new dashboard tests)
```

The 12 new tests cover: both pages parse (via `vm.Script`), the gate
provably rejects invalid JS, both are IIFE-wrapped with no `eval` or
`new Function`, the ROOT-01 cache fix, out-of-order response discarding,
the escaper's character coverage, no external resource, the admin token
never appearing in a URL, and the two dashboards linking to each other.

> **Pre-existing environment note.** `node --test tests/js/` — the
> *directory* form the CI workflow uses — fails on the Node 24 installed
> here with `Cannot find module`, a Node 20 → 24 behaviour change in
> directory discovery. Verified to fail identically with this new file
> removed, so it is **not** caused by this release. CI pins Node 20, where
> the directory form works; locally, use the glob form above. The CI
> workflow was deliberately not modified.

## 8. What was not run, and why

| Not run | Reason |
|---|---|
| Protected holdout evaluations | `HOLDOUT_EXECUTION_ALLOWED = FALSE` |
| Production test conversations | `PRODUCTION_TEST_CHAT_ALLOWED = FALSE`. Every probe ran locally against `data/products.json`. |
| nothing — the JS suite WAS run | `node --test "tests/js/*.test.mjs"` -> **58 passed, 0 failed** (46 pre-existing widget tests + 12 new dashboard tests). |
| Load / soak testing | out of scope; latency is measured through the golden evaluation's p50/p95/p99 instead |
