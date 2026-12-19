# V2.31 — Customer Intelligence, AI Seller Quality & Control Center

Branch `feature/v2.31-customer-intelligence` · base `main` @ `9c8d68b` ·
app version `2.31.0`.

**Overall status: `V2_31_PARTIAL_IMPLEMENTATION`** — see
[the final report](V2_31_FINAL_IMPLEMENTATION_REPORT.md) for why, and
[the status table](V2_31_STATUS_TABLE.md) for the per-stage breakdown.

---

## Read in this order

| # | Document | Read it for |
|---|---|---|
| 1 | [V2_31_FINAL_IMPLEMENTATION_REPORT.md](V2_31_FINAL_IMPLEMENTATION_REPORT.md) | the whole release in one place, including what was deliberately not done |
| 2 | [V2_31_STATUS_TABLE.md](V2_31_STATUS_TABLE.md) | stage and section status with evidence; Section 48 acceptance criteria |
| 3 | [V2_31_BASELINE_AUDIT.md](V2_31_BASELINE_AUDIT.md) | the measured starting state and all 12 findings |
| 4 | [V2_31_DASHBOARD_USER_GUIDE.md](V2_31_DASHBOARD_USER_GUIDE.md) | **for operators** — how to actually use the Control Center |
| 5 | [V2_31_RELEASE_CHECKLIST.md](V2_31_RELEASE_CHECKLIST.md) | authorization boundaries, gates, sign-off |

## Reference

| Document | Covers |
|---|---|
| [V2_31_IMPLEMENTATION_PLAN.md](V2_31_IMPLEMENTATION_PLAN.md) | what was built per stage and why, module by module |
| [V2_31_ANALYTICS_ARCHITECTURE.md](V2_31_ANALYTICS_ARCHITECTURE.md) | how a question becomes a number; time, provenance, events, correlation |
| [V2_31_ANALYTICS_DATA_DICTIONARY.md](V2_31_ANALYTICS_DATA_DICTIONARY.md) | every field, every vocabulary, every environment variable |
| [V2_31_DASHBOARD_ARCHITECTURE.md](V2_31_DASHBOARD_ARCHITECTURE.md) | the 13 endpoints, the 14 sections, the honesty rules enforced in the API |
| [V2_31_SECURITY_PRIVACY_REPORT.md](V2_31_SECURITY_PRIVACY_REPORT.md) | authorization, redaction, export security, isolation, 2 accepted observations |
| [V2_31_DATABASE_MIGRATION_AND_ROLLBACK.md](V2_31_DATABASE_MIGRATION_AND_ROLLBACK.md) | why there is no migration; backup, deploy, verify, rollback |
| [V2_31_REGRESSION_REPORT.md](V2_31_REGRESSION_REPORT.md) | baseline vs final, and the 6 regressions this work caused and resolved |

## Investigation reports

| Document | Verdict |
|---|---|
| [V2_31_CUSTOMER_INTELLIGENCE_REPORT.md](V2_31_CUSTOMER_INTELLIGENCE_REPORT.md) | re-reads the December 2026 audit: the 14.2 % no-result rate was overstated, and why |
| [V2_31_FAQ_ROUTING_REPORT.md](V2_31_FAQ_ROUTING_REPORT.md) | **COMPLETED** — 7 of 9 audit questions improved; 3 FAQ content gaps proposed for approval |
| [V2_31_PRODUCT_RELEVANCE_REPORT.md](V2_31_PRODUCT_RELEVANCE_REPORT.md) | **PARTIAL** — V2.30m was never implemented; built, tested, shipping in shadow mode, and the measured reason why |
| [V2_31_RECIPE_AND_BASKET_REPORT.md](V2_31_RECIPE_AND_BASKET_REPORT.md) | **PARTIAL** — V2.30 work verified intact; 4 context defects reproduced; 1 candidate fix reverted |

---

## The three things worth knowing

1. **The audit's worst number was a measurement bug.** "31 no-results out
   of 31 recipe questions" came from a hardcoded `matches_count=0`, not
   from a broken workflow. Recipe shopping was working.

2. **The dashboard's period inconsistency was a cache-invalidation
   defect**, not an aggregation defect: the period selector reloaded only
   the visible panel. Every other tab kept serving the previous period.

3. **The relevance gate is deliberately not enforcing.** It was built,
   wired, measured against 11 627 real questions, and found to delete
   correct answers for misspelled and non-Slovak product names. It ships
   in shadow mode, following this codebase's own precedent.

## Things this release will not tell you

* Which revision is currently deployed in production — `/health` carried
  no version before this release, so it is unknowable rather than
  guessable.
* Revenue, completed orders or conversion — no verified purchase
  integration exists in this service.
* What the AI answered to any customer before conversation recording
  existed — those answers were never written down and are not
  reconstructed.
