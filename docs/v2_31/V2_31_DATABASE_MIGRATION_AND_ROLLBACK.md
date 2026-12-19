# V2.31 Database Migration & Rollback

Short answer: **there is no database and there is no migration to run.**
This document explains why, what does change on disk, how to verify it,
and how to roll back.

---

## 1. There is no relational database

This service has no SQL database, no ORM, no migration framework and no
schema DDL. Persistence is **append-only JSONL files plus a few atomic
JSON documents**, all resolved through `app/storage_paths.py` and written
through `app/durable_storage.py`.

Verified at audit: `requirements.txt` pins only fastapi, uvicorn, openai,
pydantic and tenacity. There is no database driver.

Consequences for the V2.31 brief's Section 11 and Section 48:

* "No destructive database migration" — satisfied trivially; there is
  nothing to migrate.
* "Backward-compatible, non-destructive schema migrations" — satisfied by
  additive JSONL fields, described below.
* "Preserve all historical data" — satisfied; not one byte of existing
  data is rewritten, moved or deleted.

## 2. Schema changes, all additive

| Stream | Change | Readers of old records |
|---|---|---|
| `question_analytics.jsonl` | +8 provenance/version fields, +optional `no_result_reason` | unaffected — all new keys are additive; `classify_record()` maps a missing block to `UNKNOWN_ORIGIN` |
| `events.jsonl` | +`traffic_origin`, +`analytics_schema_version`, +`app_version` | unaffected — `classify_record()` falls back to the existing `execution_context` field |
| `customer_audit.jsonl` | **none** | — |
| `backend_errors.jsonl` | **none** | — |
| `recommendation_decisions.jsonl` | **none** | — |
| `search_quality.jsonl` | **none** | — |

### Behavioural change to one existing field

`question_analytics.jsonl.matches_count` now reports the number of
products actually shown for `recipe_to_products` turns, where it
previously reported a hardcoded `0` (ROOT-05).

This is a **forward-only** correction. Historical records keep their
`0` and will still be counted as no-results by
`is_no_result_event()`. That is deliberate: back-filling them would mean
inventing a product count for turns whose product lists were never
recorded. The Control Center's Recipe Intelligence section instead carries
an explicit note that any window reaching back before this release has
inflated recipe no-result rates for this reason, and Release Monitoring
lets the two version groups be compared side by side.

## 3. New files created at runtime

Both are created lazily on first write, under `FOODLAND_DATA_DIR`.

| File | Env override | Written by | Written when |
|---|---|---|---|
| `quality_reviews.jsonl` | `QUALITY_REVIEW_LOG_PATH` | an operator recording a review | only on an explicit admin action |
| `relevance_gate_shadow.jsonl` | `RELEVANCE_GATE_SHADOW_LOG_PATH` | the shadow relevance gate | only when the gate *would* have fired |

Neither is required for the service to run. If either path is unwritable,
the failure is caught, logged and swallowed — a shadow observation or a
review write can never affect a customer response.

## 4. Pre-deployment verification

Run against the target environment **before** deploying.

```bash
# 1. Durability is configured (must already be true - BASELINE-02)
curl -s https://<service>/health | jq '.durable_storage'
#    expect foodland_data_dir_configured: true

# 2. Record the CURRENT release identity, so a rollback can be verified
curl -s https://<service>/health | jq '.release'
#    before V2.31 this key does not exist - that absence IS the baseline

# 3. Record current analytics sizes, to prove nothing was lost
curl -s -H "x-admin-token: $ADMIN_READ_TOKEN" \
     https://<service>/admin/analytics/events-summary?days=90 \
  | jq '{total_events, earliest_ts, latest_ts}'
```

## 5. Backup procedure

The data to protect is the Railway volume at
`/data/foodland-ai-agent`.

```bash
# From a Railway shell on the service, before deploying:
tar czf /tmp/foodland-analytics-$(date -u +%Y%m%dT%H%M%SZ).tgz \
    -C /data foodland-ai-agent
# then copy it off the volume to wherever backups are kept
```

Files to preserve: `question_analytics.jsonl`, `events.jsonl`,
`customer_audit.jsonl`, `backend_errors.jsonl`,
`recommendation_decisions.jsonl`, `search_quality.jsonl`,
`taxonomy_shadow.jsonl`, `user_memory.json`, `product_embeddings.json`,
`ranking_profiles/`, `learning_history/`.

> Railway volume snapshots, if enabled for this service, are an acceptable
> substitute. Confirm one exists and is recent rather than assuming it.

## 6. Deployment procedure

`GITHUB_PUSH_ALLOWED = FALSE` and `PRODUCTION_DEPLOYMENT_ALLOWED = FALSE`
for this release, so the steps below are the **prepared** procedure for a
separately authorized deployment, not something this work performs.

1. Take the backup (§5).
2. Record the pre-deployment release identity and event totals (§4).
3. Merge `feature/v2.31-customer-intelligence`.
4. Deploy. No environment variable change is required — every new
   variable has a safe default and `FOODLAND_DEPLOYMENT_ENV` is satisfied
   automatically by Railway's own `RAILWAY_ENVIRONMENT_NAME`.
5. Verify (§7).

### Optional, recommended configuration

| Variable | Suggested | Why |
|---|---|---|
| `FOODLAND_DEPLOYMENT_ENV` | `production` | explicit rather than inferred; makes `REAL_CUSTOMER` classification independent of Railway naming |
| `ADMIN_READ_TOKEN` | a fresh secret | if the deployment still relies on the legacy `ADMIN_ANALYTICS_TOKEN` |
| `ADMIN_OPERATIONS_TOKEN` | a fresh secret | required to record quality reviews |
| `RELEVANCE_GATE_MODE` | leave unset | `shadow` is the default and is the intended mode |

`RELEVANCE_GATE_MODE` has no enforcement path implemented - it is
recorded for traceability only, so setting it changes nothing. See
`V2_31_PRODUCT_RELEVANCE_REPORT.md` §4 for the measured reason.

## 7. Post-deployment verification

```bash
# Release identity is now reportable (closes BASELINE-01)
curl -s https://<service>/health | jq '.release | {app_version, git_commit_short, deployment_env, analytics_schema_version}'
#    expect app_version "2.31.0"

# Timezone source is explicit, not assumed
curl -s -H "x-admin-token: $ADMIN_READ_TOKEN" \
     https://<service>/admin/intelligence/system | jq '.display_timezone_source'
#    expect "zoneinfo" on a Linux container

# Historical data intact - compare with the pre-deployment numbers
curl -s -H "x-admin-token: $ADMIN_READ_TOKEN" \
     https://<service>/admin/analytics/events-summary?days=90 \
  | jq '{total_events, earliest_ts}'

# Both dashboards serve
curl -s -o /dev/null -w '%{http_code}\n' https://<service>/static/admin_dashboard.html
curl -s -o /dev/null -w '%{http_code}\n' https://<service>/static/admin_control_center.html

# New records carry provenance (after at least one real customer turn)
curl -s -H "x-admin-token: $ADMIN_READ_TOKEN" \
     "https://<service>/admin/intelligence/overview?period=24h&view=raw" \
  | jq '.provenance.by_origin'
```

### What "healthy" looks like in the first hours

* `provenance.by_origin.REAL_CUSTOMER` rising, `UNKNOWN_ORIGIN` flat (it
  only ever counts pre-V2.31 history).
* `provenance.customer_only_reliable` **false** for any window reaching
  back before the deploy — expected, and the banner explains it.
* Recipe no-result rate for `app_version = 2.31.0` materially lower than
  for `pre_v2_31_unversioned` in Release Monitoring. That is the ROOT-05
  fix becoming visible, and it is the single clearest success signal.

## 8. Rollback

Rollback is a plain redeploy of the previous revision. There is no schema
to revert.

1. Redeploy the previous commit through Railway.
2. Verify `/health` no longer carries `release` (or carries the previous
   version).
3. Confirm the volume is intact (§7, event totals).

### What survives a rollback

* Every analytics record written under V2.31, including the new fields.
  Old code simply ignores keys it does not know - JSONL readers in this
  codebase access fields by name with defaults.
* `quality_reviews.jsonl` and `relevance_gate_shadow.jsonl` remain on the
  volume, unread by the old code, ready if V2.31 is redeployed.

### What is lost on rollback

* The Control Center and the `/admin/intelligence/*` endpoints (the old
  dashboard keeps working - it was never removed).
* Provenance, language and version on records written *after* the
  rollback.
* The ROOT-05 fix: recipe turns resume recording `matches_count=0` and
  resume inflating the no-result rate.

### Nothing needs undoing

No file is rewritten, no record is deleted, no path is repointed, no
environment variable is required. A rollback is therefore safe at any
point and needs no data repair.

## 9. Data-loss risk assessment

| Risk | Assessment |
|---|---|
| Deploying with an unmounted volume | **Pre-existing**, unchanged by V2.31. `/health.durable_storage.foodland_data_dir_configured` and the Control Center's System Health both surface it; System Health shows a red notice when it is false. |
| Torn write during a crash | `app/durable_storage.py` atomic writes for JSON documents; JSONL appends are line-oriented and a corrupt final line is skipped by every reader. |
| One corrupt row breaking a report | Handled — `read_window()` skips an unparseable line and continues, matching `customer_audit`'s existing rule. |
| Unbounded growth of the new files | `quality_reviews.jsonl` grows only by hand. `relevance_gate_shadow.jsonl` grows only on gated observations — 14 distinct tokens across 11 627 corpus questions, so the expected rate is very low. Neither is on a per-request path. |
| Export exhausting memory | Bounded at 50 000 rows / 200 000 scanned records, with truncation disclosed. |
