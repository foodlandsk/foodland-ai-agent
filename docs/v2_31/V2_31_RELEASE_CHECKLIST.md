# V2.31 Release Checklist

Branch: `feature/v2.31-customer-intelligence`
Base: `main` @ `9c8d68b`
App version: `2.31.0`

---

## A. Authorization boundaries — what this work did and did not do

| Flag | Value | Honoured |
|---|---|---|
| `LOCAL_CODE_INSPECTION_ALLOWED` | TRUE | yes — full audit performed |
| `LOCAL_IMPLEMENTATION_ALLOWED` | TRUE | yes |
| `LOCAL_TESTING_ALLOWED` | TRUE | yes — full suite + golden + conversation |
| `LOCAL_DATABASE_MIGRATIONS_ALLOWED` | TRUE | n/a — there is no database; all schema changes are additive JSONL fields |
| `LOCAL_COMMITS_ALLOWED` | TRUE | yes |
| `AUTHORIZED_READ_ONLY_PRODUCTION_VERIFICATION_ALLOWED` | TRUE | yes — one unauthenticated `GET /health` |
| `GITHUB_PUSH_ALLOWED` | **FALSE** | **nothing pushed** |
| `PRODUCTION_DEPLOYMENT_ALLOWED` | **FALSE** | **nothing deployed** |
| `PRODUCTION_DATABASE_MIGRATION_ALLOWED` | FALSE | nothing run against production |
| `PRODUCTION_DATA_DELETION_ALLOWED` | FALSE | no data deleted anywhere |
| `PRODUCTION_DATABASE_RESET_ALLOWED` | FALSE | n/a |
| `PRODUCTION_VOLUME_RESET_ALLOWED` | FALSE | not touched |
| `PRODUCTION_ENVIRONMENT_VARIABLE_CHANGES_ALLOWED` | FALSE | **none changed**; every new variable has a safe default |
| `PRODUCTION_TEST_CHAT_ALLOWED` | **FALSE** | **no chat request was sent to production.** Every probe ran locally against `data/products.json`. |
| `HOLDOUT_EXECUTION_ALLOWED` | FALSE | no holdout evaluation executed |
| `SECRET_EXPOSURE_ALLOWED` | FALSE | no secret read, logged or written |
| `AUTOMATIC_PRODUCTION_CATALOG_MUTATION_ALLOWED` | FALSE | nothing mutates the catalog; asserted by test |
| `UNAUTHORIZED_KNOWLEDGE_BASE_PUBLICATION_ALLOWED` | FALSE | `data/knowledge.json` **unmodified**; FAQ proposals are documentation only |
| `EXTERNAL_NOTIFICATION_ACTIVATION_ALLOWED` | FALSE | no email/webhook/scheduler wired |

## B. Code review

- [x] No second implementation of search, ranking, intent routing, execution context or admin auth
- [x] Every new module documents *why it exists* against a measured finding
- [x] Every new threshold is justified from measurement, not chosen for roundness
- [x] No new runtime dependency (`requirements.txt` unchanged)
- [x] Customer-facing path adds no network call, no model call, no blocking dependency
- [x] Every analytics write failure is caught and swallowed
- [x] New modules pass `ruff` for every rule the repository is otherwise clean on; remaining findings are two deliberate, documented `except Exception` guards on non-fatal paths and import-order notes shared with the existing code
- [x] `python -m compileall app/` clean

## C. Data and migration

- [x] No relational database, no migration framework, nothing to migrate
- [x] Every schema change additive; no record rewritten, moved or deleted
- [x] Old readers unaffected by new fields (`classify_record()` falls back, then to UNKNOWN)
- [x] Two new files created lazily, neither required for the service to run
- [x] `matches_count` correction is forward-only; historical rows keep their value and the UI says so
- [x] Backup, verification and rollback procedures written (`V2_31_DATABASE_MIGRATION_AND_ROLLBACK.md`)
- [x] Rollback requires no data repair

## D. Security and privacy

- [x] All 13 new endpoints scoped; 401 unauthenticated, 403 on insufficient scope, 404 when unconfigured
- [x] Review write requires OPERATIONS, not READ — and deliberately not PROMOTION
- [x] No public customer-conversation endpoint
- [x] Identity/secret absence asserted over the live response body, not by inspection
- [x] CSV formula injection neutralised; verified end-to-end with a real injected customer message
- [x] Export field denylist fails closed
- [x] Reviewer identity pseudonymous
- [x] Provenance ContextVar unbinds in a `finally`, asserted including on exception
- [x] Customer text treated as data only; nothing V2.31 adds can be driven by message content
- [x] Two accepted low-severity observations documented with reasoning
- [x] **No unresolved critical security findings**

## E. Quality gates

- [x] Baseline established *before* any change: 3267 passed / 2 skipped / 0 failed, golden 58/58, conversation 7/7
- [x] Final suite on the release code: **3635 passed / 2 skipped / 0 failed** — totals reconcile exactly (3267 + 368 new)
- [x] Final golden/conversation on the release code: **58/58 and 7/7**, `recall@5` bit-identical to baseline
- [x] Frontend gate: **58 Node tests passing** (`node --test "tests/js/*.test.mjs"`)
- [x] Full suite re-run after every stage
- [x] Golden + conversation evaluation re-run after every stage that could affect routing
- [x] Not one existing test weakened, skipped or had an assertion removed
- [x] Not one expected result changed
- [x] Every regression this work caused was fixed or reverted, never accommodated

### Regressions caused and resolved during development

| Regression | Caused by | Resolution |
|---|---|---|
| 2 failures — bulk-company product question routed to FAQ | V2.31c marker breadth | product-request guard added; both pass |
| `rice_jasmine_002` + critical `conv_sushi_matrix_001` | relevance gate treating `5kg` / `aku` as identities | measurement + length + stem guards; both pass |
| 3 failures in `test_core.py` | relevance gate treating Slovak verbs as identities | lookup-scope cap; all pass |
| 30 then 13 failures across budget/price/store suites | relevance gate **enforcing** | **gate moved to shadow mode**; all pass |
| `bez X` exclusion change | V2.31e attempt | **reverted** — measured as neither necessary nor sufficient |

## F. Documentation

- [x] 15 documents under `docs/v2_31/`
- [x] Every finding carries a reproduction command or a verbatim measurement
- [x] Every PARTIAL/BLOCKED status carries its evidence
- [x] Operator guide written for the people who will actually use the dashboard
- [x] FAQ content gaps written as **proposals requiring approval**, never published

## G. Pre-deployment (for a separately authorized deployment)

- [ ] Volume backup taken (`V2_31_DATABASE_MIGRATION_AND_ROLLBACK.md` §5)
- [ ] Pre-deployment `/health` and event totals recorded
- [ ] `ADMIN_OPERATIONS_TOKEN` provisioned if quality reviews are to be used
- [ ] `FOODLAND_DEPLOYMENT_ENV=production` set explicitly (optional but recommended)
- [ ] `RELEVANCE_GATE_MODE` left **unset** — shadow is intended
- [ ] Release authorization obtained

## H. Post-deployment verification

- [ ] `/health.release.app_version == "2.31.0"`
- [ ] `/admin/intelligence/system` → `display_timezone_source == "zoneinfo"`
- [ ] Event totals match the pre-deployment figures (no data loss)
- [ ] Both dashboards return 200
- [ ] After real traffic: `provenance.by_origin.REAL_CUSTOMER` rising
- [ ] Release Monitoring shows a materially lower recipe no-result rate for `2.31.0` than for `pre_v2_31_unversioned` — the clearest ROOT-05 success signal

## I. First-week monitoring

- [ ] No-result rate by intent, customer view only — compare against the corrected baseline, not the 14.2 % figure
- [ ] `duplicates_removed` in the commerce funnel — how much the old numbers were inflated
- [ ] `relevance_gate_shadow.jsonl` — collect observations; do **not** enforce
- [ ] FAQ → support routing misses — the source of the next routing fix
- [ ] Alerts with sufficient sample size only
- [ ] Latency p95 against the 504 ms baseline

## J. Known limitations shipped deliberately

| Limitation | Where documented |
|---|---|
| Relevance gate observes, does not enforce | `V2_31_PRODUCT_RELEVANCE_REPORT.md` §4-5 |
| Context follow-ups work only for dishes with approved grounded quantities | `V2_31_RECIPE_AND_BASKET_REPORT.md` §2 |
| `"Bez X."` still recommends the excluded product | `V2_31_RECIPE_AND_BASKET_REPORT.md` §3 |
| Order cancellation / blocked account have no FAQ content | `V2_31_FAQ_ROUTING_REPORT.md` §7 |
| No XLSX export | `V2_31_DASHBOARD_ARCHITECTURE.md` §9 |
| No verified purchases, revenue or completed orders | everywhere they would appear |
| Evaluation fixture is 305 products behind production | `V2_31_CUSTOMER_INTELLIGENCE_REPORT.md` §4 |
| Historical records have no provenance, language or version | surfaced as a banner in the UI |

## K. Sign-off

- [x] Implementation complete for every stage that could be completed with evidence
- [x] Partial stages reported as partial, with reproductions
- [x] Nothing pushed, nothing deployed, no production configuration changed
- [ ] **Release authorization — pending. Not granted by this work.**
