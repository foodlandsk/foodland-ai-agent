# V2.31 Baseline Audit

Audit date: 2026-12-19
Branch created from: `main` @ `9c8d68b0ada0fffe6bd77d5d3db664f884a2428a`
("Recommend the cheapest covering package for grounded recipe rows")
Working branch: `feature/v2.31-customer-intelligence`

This document records the **measured** starting state. Nothing in it is
inferred from the roadmap or from previous release notes: every number
below was produced by a command run against this repository on the audit
date, and the command is named so it can be re-run.

---

## 1. Repository state at audit time

| Item | Value |
|---|---|
| Local repository | `C:\Users\UNIRIA\dev\foodland-ai-agent-main` |
| Branch at audit | `main` |
| HEAD commit | `9c8d68b` |
| Uncommitted changes | none in `app/`, `tests/`, `data/`, `docs/` (only untracked `.claude/` and 6 untracked `eval/results/*` diagnostic directories) |
| Python | 3.12 |
| `app/` modules | 59 Python files |
| `app/main.py` | 11 780 lines |
| HTTP routes | 48 (`@app.*` decorators in `app/main.py`) |
| Admin dashboard | `app/admin_dashboard.html`, 661 lines, served via `app.mount("/static", ...)` |

`AGENTS.md` and `CLAUDE.md` **do not exist** in this repository. Project
instructions live in `docs/` (82 markdown files) and in the extensive
module docstrings; both were read before any change was made.

## 2. Measured regression baseline

All three gates were executed locally before any V2.31 change.

### 2.1 Unit / integration suite

```
python -m pytest -q --basetemp=<scratch>/pytest-tmp
-> 3267 passed, 2 skipped in 808.06s
```

This **exactly matches** the historical baseline recorded in the V2.31
brief (3267 passed / 2 skipped / 0 failed).

> **Environment finding (not a code defect).** A first run without
> `--basetemp` produced `1 failed, 2885 passed, 2 skipped, 381 errors`.
> Every one of the 381 errors was the same
> `PermissionError: [WinError 5] Access is denied` raised inside pytest's
> own `tmp_path` factory for `AppData\Local\Temp\pytest-of-UNIRIA`, and
> the single failure
> (`test_core.py::TestAutocomplete::test_endpoint_unaffected_without_profile`)
> was collateral from the same cause. Redirecting pytest's base temp
> directory into the session scratchpad resolves all 382 without touching
> a single test or assertion. **Every V2.31 test run in this release uses
> `--basetemp`,** and that is a harness invocation detail only.

### 2.2 Golden + conversation evaluation

```
python scripts/run_evaluation.py --full
-> Gate: PASS
   Golden cases        58/58 (100.0%)
   Conversation cases   7/7  (100.0%)
   Context contamination rate 0.000
   Avg eligibility precision  1.0
   Avg precision@5            1.0
   Avg recall@5               0.4686
   MRR                        1.0
   Taxonomy coverage          0.467
   Latency p50/p95/p99 (ms)   112.67 / 504.05 / 1084.27
```

Also matches the documented baseline (58/58, 7/7).

**The authoritative V2.31 baseline is therefore: 3267 passed, 2 skipped,
0 failed, golden 58/58, conversation 7/7, latency p50 112.7 ms /
p95 504.1 ms / p99 1084.3 ms.**

## 3. Production verification (read-only)

`GET https://foodland-ai-agent-production.up.railway.app/health` —
unauthenticated, read-only, no side effects. Observed:

| Field | Value |
|---|---|
| `status` | `ok` |
| `products` | **2445** |
| `knowledge.FAQ` | 78 |
| `knowledge.Recipes` | 58 |
| `knowledge.IntentMapping` | 288 |
| `durable_storage.foodland_data_dir_configured` | **true** |
| `durable_storage.foodland_data_dir` | `/data/foodland-ai-agent` |
| `durable_storage.ranking_profile_dir_uses_git_tracked_default` | false |
| `durable_storage.learning_history_dir_uses_unmounted_default` | false |
| `learning.active_ranking_config` | `v1` |
| `search_quality.last_quality_report_status` | `insufficient_data` |
| `search_quality.production_quality_baseline_present` | false |

### 3.1 BASELINE-01 — the deployed application version is not verifiable

`/health` exposes no application version, no git commit, no catalog
snapshot identity and no analytics schema version.
`FastAPI(..., version="0.1.0")` is a static literal that has never been
bumped. **It is therefore impossible, by any read-only mechanism, to
establish which code revision is currently serving production.** Every
statement in this release about "the currently deployed version" is
accordingly withheld rather than guessed. Closing this gap is Section 40
work and is implemented in V2.31a/h.

### 3.2 BASELINE-02 — persistence is correctly configured in production

`foodland_data_dir_configured: true` with a `/data/...` mount path, and
both the ranking-profile and learning-history directories resolve off the
volume rather than off the git-tracked/unmounted defaults. Analytics
JSONL files (`question_analytics.jsonl`, `events.jsonl`,
`customer_audit.jsonl`, ...) inherit the same base directory through
`app/storage_paths.py`. **Section 11 persistence is already satisfied in
production** and needs verification, not reconstruction.

### 3.3 BASELINE-03 — catalog snapshot parity gap (confirms V2.30l)

| Catalog | Products | Source |
|---|---:|---|
| Production live feed | 2445 | Google Merchant feed, refreshed every 180 min |
| `data/products.json` (evaluation fixture) | 2140 | snapshot, file mtime 2026-08-14 |

Delta: **305 products**, i.e. the evaluation fixture covers 87.5 % of the
live assortment. `data/knowledge.json` carries matching 2140-row
`Alternatives`/`CrossSell` sections, so the fixture is internally
consistent — it is simply four months old. Fixture sha256 (first 16 hex):
`c2881106d6efc60e`, 1 969 807 bytes.

Consequence for this audit: **a local probe that finds no product cannot
by itself prove a production catalog gap.** Every product-level finding
below states which catalog it was verified against.

## 4. Analytics foundation — measured architecture

### 4.1 Streams that exist today

| Stream | Writer | Path env var | Provenance field |
|---|---|---|---|
| Question analytics | `log_question()` | `ANALYTICS_LOG_PATH` | **none** |
| Engagement events | `log_event()` | `EVENTS_LOG_PATH` | `execution_context`, `learning_eligible` |
| Backend errors | `log_backend_error()` | `ERROR_LOG_PATH` | none |
| Customer conversations | `app/customer_audit.py` | `CUSTOMER_AUDIT_LOG_PATH` | gated to CUSTOMER at write time |
| Recommendation decisions | `log_recommendation_decision()` | `RECOMMENDATION_DECISIONS_LOG_PATH` | `learning_eligible` |
| Search-quality traces | `app/search_quality.py` | `SEARCH_QUALITY_LOG_PATH` | gated |
| Taxonomy shadow | `log_taxonomy_shadow()` | `TAXONOMY_SHADOW_LOG_PATH` | none |

`app/execution_context.py` already defines five explicit modes
(CUSTOMER / EVALUATION / LEARNING / SHADOW / ADMIN_TEST). This is a real,
load-bearing foundation for Section 8 and **must be reused, not
duplicated**.

### 4.2 ROOT-01 — the dashboard serves stale data from the previous period

`app/admin_dashboard.html` keeps a `loadedPanels` `Set`. The period
`<select>` handler calls `reloadActivePanel()`, which reloads **only the
currently visible panel**; every other panel keeps
`loadedPanels.has(name) === true` and is therefore never refetched. An
operator who loads "Prehľad" at 30 days, switches to 7 days, then clicks
"Otázky" is shown **30-day question data under a 7-day filter**, with no
indication that the two disagree.

This is the primary, fully reproducible cause of the audit observation
*"the reporting periods appeared inconsistent when changing dashboard
filters."* It is a frontend cache-invalidation defect, not a backend
aggregation defect.

### 4.3 ROOT-02 — per-endpoint default periods disagree

`days` defaults differ across endpoints that the dashboard presents side
by side: `/admin/analytics/summary` = 7,
`/admin/analytics/events-summary` = 30, `/admin/analytics/events-detail`
= 1. Any caller that omits `days` silently gets a different window per
section.

### 4.4 ROOT-03 — "all history" is unreachable; periods are rolling, not calendar

`read_jsonl_events()` computes
`safe_days = max(1, min(int(days or 7), 90))` and
`since = now - safe_days * 86400`. Consequences:

* `days=0` / `days=None` silently become **7**, not "all".
* Any period beyond **90 days** is silently clamped to 90 — "All available
  history" cannot be expressed.
* The window is **rolling from the instant of the request**, so two calls
  seconds apart cover different spans and "last 7 days" never aligns with
  a calendar boundary in any timezone.
* There is **no timezone handling at all**: records store a bare Unix
  `ts`, and the only timezone-aware code in the stack is the dashboard's
  `toLocaleString("sk-SK")`.

### 4.5 ROOT-04 — question analytics carry no provenance (Section 8 blocker)

`log_question()` writes `ts`, `client_hash`, `message`, `matches_count`,
`intent`, `session_id`, `primary_intent`, `subject`, `interaction_id` —
and **no execution context, no language, no application version, no
latency, no answer status, no no-result reason**. `events.jsonl` has
carried `execution_context` since V2.15d.3, but the question stream —
which is what every headline metric in the audit (total questions, unique
clients, sessions, no-result rate, intent distribution) is computed from —
has never carried it.

Therefore: **real customer traffic cannot currently be separated from
ADMIN_TEST / EVALUATION / smoke traffic in any question-level metric.**
The audit's own caveat ("customer traffic was not reliably separated from
development, evaluation and smoke-test traffic") is confirmed at the
schema level. Note `log_question()` is only *called* when
`execution_context.emit_customer_analytics` is true, which today means
CUSTOMER only — but nothing in a historical record proves that, and a
future caller could change it silently.

### 4.6 ROOT-05 — recipe_to_products no-result rate is a measurement artifact

This is the highest-value finding of the audit.

`app/workflow_executor.py` logs the recipe shopping workflow with a
**hardcoded `matches_count=0`** in both branches:

* line 562 (primary turn): `m.log_question(..., client_key, 0, intent=intent, ...)`
  where `intent == "recipe_to_products"` precisely when `recipe_products`
  is **non-empty**;
* line 635 (follow-up turn): `m.log_question(..., client_key, 0, intent="recipe_to_products", ...)`
  with `_followup_products` ignored.

`is_no_result_event()` (`app/main.py:8121`) classifies any
`recipe_to_products` record with `matches_count == 0` as a no-result.
Every recipe shopping turn is therefore counted as a no-result **no
matter how many products it actually recommended**.

This explains the audit's otherwise implausible figure of exactly
**31 no-results out of exactly 31 recipe_to_products questions (100 %)**,
and it means the headline **14.2 % no-result rate is overstated**: at
least 31 of the 55 no-results are recording artifacts, not customer-facing
failures. Both call sites additionally omit `interaction_id`, breaking
correlation for the recipe workflow.

Verified directly: a local probe of *"Chcem robit Pad Thai pre 6. Co
potrebujem?"* returns `intent=recipe_to_products` with **5 products** and
a complete shopping-list answer, while the analytics record for that same
turn would say `matches_count=0`.

### 4.7 ROOT-06 — no event idempotency

`log_event()` appends unconditionally. `event_id` is accepted from the
client and stored but never used for deduplication, so a retried or
double-fired widget event inflates impressions / clicks / cart counts.
There is no canonical event-name registry either: the live stream uses
`search_submit`, `impression`, `click`, `add_to_cart_attempt`,
`add_to_cart_confirmed`, `feedback`, while Section 10 names a twelve-event
canonical model.

### 4.8 ROOT-07 — conversation answers exist but are invisible to the operator

`app/customer_audit.py` **does** durably record the actual
customer-visible answer, intent, workflow, latency, status code and an
allowlisted product summary for every CUSTOMER turn, and
`GET /admin/audit/conversations` already exposes it. The existing
dashboard has **no section that calls it** — hence the audit observation
that "the existing dashboard did not provide complete individual AI
answers." The data is largely there; the surface is missing.

Fields the audit requires that the audit record does **not** carry:
language, traffic origin, application version, catalog version, no-result
reason, feedback linkage, price/availability snapshot provenance.

## 5. AI quality — reproduced customer cases

Probe: `app.evaluation.adapter.make_chat_fn()` (the same
`_chat_internal()` pipeline a customer request takes), run against the
local 2140-product fixture, EVALUATION context, no production traffic
generated. Verbatim results are in
`V2_31_FAQ_ROUTING_REPORT.md` and `V2_31_PRODUCT_RELEVANCE_REPORT.md`.

| # | Customer question | Observed intent | Products | Verdict |
|---|---|---|---:|---|
| Q1 | `Potrebujem stornovat objednavku` | product_search | 0 | WRONG_INTENT + KNOWLEDGE_GAP |
| Q2 | `Storno objednavky` | product_search | 0 | WRONG_INTENT + KNOWLEDGE_GAP |
| Q3 | `chcem objednat na dobierku` | product_search | 0 | WRONG_INTENT (answer text was FAQ-ish) |
| Q4 | `preco moj ucet blokovany` | product_search | 0 | WRONG_INTENT + KNOWLEDGE_GAP |
| Q5 | `doprava zadarmo` | faq | 0 | **CORRECT** (quotes the 49 € threshold) |
| Q6 | `Kedy je doprava zdarma` | faq | 0 | **WRONG_ANSWER** — returns the delivery-*methods* FAQ |
| Q7 | `Kde sa nachadza kamenna predajna?` | faq | 0 | **CORRECT** (address + hours) |
| Q8 | `Zlavovy kod` | product_search | 5 | WRONG_INTENT — returned iced teas |
| Q9 | `dostanem lepsiu cenu na ico?` | product_search | 5 | WRONG_INTENT — returned plastic menu boxes |
| Q10 | `Ake suroviny na sushi predavate?` | recipe_to_products | 6 | CORRECT |
| Q11 | `Chcem robit Pad Thai pre 6. Co potrebujem?` | recipe_to_products | 5 | CORRECT |
| Q12 | `Mate koji ryzu?` | product_search | 5 | WRONG_PRODUCT — generic rice categories |
| Q13 | `Mate kansui?` | product_search | 0 | CATALOG_GAP (correctly empty) |
| Q14 | `Edamame` | related_products | 5 | CORRECT |
| Q15 | `Ktore rezance su vhodne na bumbo nambo` | product_search | 4 | PARTIALLY_CORRECT — instant noodles, not rice noodles |
| Q16 | `Chcem volaco pre pescatarianov` | product_search | 0 | INCOMPLETE |
| Q17 | `kolko kusov je v kartone rezancov than thuy` | product_search | 5 | PARTIALLY_CORRECT — right family, question unanswered |
| Q18 | `Teriyaki omacka bezlepkova LEE KUM KEE 368 g` | product_search | 5 | UNVERIFIABLE locally (see below) |
| Q19 | `Hot pot` | product_search | 5 | CORRECT |

### 5.1 ROOT-08 — support questions fall through FAQ into product search

Q1/Q2 **do** satisfy `is_faq_intent()` (`objednavku` contains the
`objednav` marker), so the FAQ branch is entered — but
`data/knowledge.json` has **zero** records matching `storn` or `zrus`,
so no FAQ answer is found and the cascade falls through to product
search. The root cause for order-cancellation is therefore a
**knowledge-base gap plus a missing support-escalation fallback**, not a
marker-list gap.

Q4 ("blocked account"), Q8 ("discount code") and Q9 ("IČO price") are
genuine **marker-list** gaps: `FAQ_INTENT_MARKERS` contains neither
`ucet`/`blokovan`, nor `zlav`/`kupon`/`kod`, nor `ico`/`firm`/`velkoobchod`.
For Q8 and Q9 the FAQ content *does* exist — `Kde zadám zľavový kupón?`,
`Môžem nakupovať na firmu?`, `Aký je rozdiel medzi registráciou ako
súkromná osoba a firma` — so these are pure routing losses on questions
Foodland can already answer correctly.

### 5.2 Verified FAQ coverage vs. gaps (`data/knowledge.json`, 78 records)

| Topic | Records | Status |
|---|---:|---|
| Free shipping (`Kedy je doprava zadarmo?`) | 1 | present |
| Physical store + opening hours | 13 / 3 | present |
| Discount coupon (`Kde zadám zľavový kupón?`) | 1 | present |
| B2B / company purchase / IČO | 3 | present |
| Cash on delivery | 5 | present |
| Order tracking | 2 | present |
| **Order cancellation (`storn`, `zruš`)** | **0** | **GAP** |
| **Blocked account (`blokov`)** | **0** | **GAP** |
| **Wholesale / B2B pricing (`veľkoobchod`)** | **0** | **GAP** |

All 78 records carry `FAQ_status: source_backed` and a `FAQ_checked_at`
date, so the authoritative-source discipline Section 22 requires already
exists in the data model. The three gaps above are **business content
that requires human approval** and are therefore delivered as *proposals*,
never as published answers.

### 5.3 ROOT-09 — V2.30m was never implemented

```
grep -rn "2\.30m|2_30m|relevance_gate|Relevance Gate" --include=*.py --include=*.md .
-> 0 matches
```

There is no ingredient-resolution relevance gate in the codebase, no test
file for one, and no document describing one. Q12 (`koji ryzu` →
generic rice) is the live symptom. Status for Section 23:
**NOT implemented** (not "implemented and preserved").

### 5.4 Catalog evidence for the product cases (local fixture, 2140 products)

| Term | Title+description hits | Reading |
|---|---:|---|
| `kansui` | **0** | genuine missing-product demand |
| `koji` | 7, of which exactly 1 is koji-related (`Miso pasta Hikari Enjuku Koji Mutenka 375g`) | **no koji rice exists**; the 5 rice products returned are wrong |
| `teriyaki` | 19 (18 in title) | many teriyaki sauces exist |
| `lee kum kee` | 37 | the brand is well represented |
| `teriyaki` ∩ `lee kum kee` | **0** | the exact product named in Q18 is absent **from the fixture** |
| `edamame` | 3 | correct answer available |
| `pescatar` | 0 | no dietary tag for pescatarian |

Q18 is explicitly marked **UNVERIFIABLE**: the customer named a product by
exact title, brand and pack size, which is the signature of a product
they were looking at on the live site. Since production carries 305 more
products than the fixture, the locally-observed wrong result may be a
fixture artifact. It is recorded as a catalog-parity question, **not** as
a proven production relevance defect.

## 6. Commerce and behavioural baseline

* `events.jsonl` already distinguishes `add_to_cart_attempt` from
  `add_to_cart_confirmed` (36 vs 35 in the audit window), so Section 48's
  attempt/confirmed requirement is partly met at the data level.
* **No verified-purchase integration exists anywhere in the codebase.**
  There is no order API, no payment webhook, no fulfilment feed. Revenue
  and completed orders therefore **cannot** be reported, and the
  `conversion` event weight in `TRENDING_EVENT_WEIGHTS` must not be read
  as a purchase.
* `app/behavioral.py` computes impressions / clicks / add_to_cart and a
  smoothed score behind a cold-start gate. It reads `events.jsonl`, which
  **does** carry `execution_context` — so customer-only behavioural
  ranking is achievable, but records written before V2.15d.3 have
  `execution_context: null` and are currently treated as CUSTOMER.
  Historical contamination is therefore **possible but bounded**, and no
  ranking data is reset in this release.

## 7. Security and privacy baseline

| Control | State |
|---|---|
| Admin authorization | `app/admin_auth.py`, three scopes (READ / OPERATIONS / PROMOTION), `secrets.compare_digest`, 404 when unconfigured |
| PII redaction | `redact_pii()` applied at write time to question and answer text |
| Identity | salted sha256, 24 hex chars; raw IP only when `ANALYTICS_INCLUDE_IP=true` (default false) |
| Atomic writes | `app/durable_storage.py` |
| Public conversation endpoints | none — every `/admin/*` route requires a scope |
| **CSV / XLSX export** | **does not exist** — no export endpoint, therefore no formula-injection protection to review |
| **Server-side pagination** | **does not exist** — every admin reader is `limit`-capped but offset-less |

## 8. Consolidated baseline findings

| ID | Finding | Severity | Stage |
|---|---|---|---|
| BASELINE-01 | Deployed application version not verifiable | High | a / h |
| BASELINE-02 | Production persistence correctly configured | — (good) | a |
| BASELINE-03 | Catalog parity gap, 2445 vs 2140 | Medium | g |
| ROOT-01 | Dashboard serves stale cross-period data | **Critical** | a / b |
| ROOT-02 | Per-endpoint default periods disagree | High | a |
| ROOT-03 | No "all history", 90-day clamp, rolling non-calendar windows, no timezone | High | a |
| ROOT-04 | Question analytics carry no provenance | **Critical** | a |
| ROOT-05 | recipe_to_products no-results are a hardcoded-zero artifact | **Critical** | a |
| ROOT-06 | No event idempotency, no canonical event registry | High | a |
| ROOT-07 | Conversation answers recorded but not surfaced | High | b |
| ROOT-08 | Support questions fall through FAQ into product search | **Critical** | c |
| ROOT-09 | V2.30m relevance gate never implemented | High | d |

## 9. What this audit deliberately does not claim

* It does not claim any of the December 10 dashboard aggregates are
  correct. They are reproduced as *observations*; ROOT-04 and ROOT-05
  show at least two reasons they cannot be trusted as customer-only
  metrics.
* It does not claim the production deployment still contains these
  defects, because BASELINE-01 makes the deployed revision unknowable.
  Every finding is stated against `9c8d68b`, the local HEAD.
* It does not reconstruct any historical AI answer. Answers that were
  never written to `customer_audit.jsonl` remain permanently unavailable
  and are reported as such, never synthesised.
