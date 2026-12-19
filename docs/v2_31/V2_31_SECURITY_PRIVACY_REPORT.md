# V2.31 Security & Privacy Report

Scope: everything V2.31 adds, plus a review of the controls it inherits.
Sections 45 and 48 of the brief.

---

## 1. Summary

| Control | State after V2.31 |
|---|---|
| Admin authorization on every new endpoint | PASS — 13/13 scoped, verified by test |
| Public customer-conversation endpoints | PASS — none exist |
| Scope separation (read vs write) | PASS — review write requires OPERATIONS, not READ |
| CSV formula-injection protection | PASS — new, with a field denylist |
| PII redaction | PASS — inherited, unchanged, re-verified |
| Identity exposure | PASS — salted hashes only in every new view |
| Secret exposure | PASS — no secret reachable through any new endpoint |
| Cross-session / cross-request leakage | PASS — provenance scope unbinds in a `finally` |
| Hidden model reasoning exposure | PASS — not recorded, not exposed |
| Prompt injection from customer text | PASS — customer text is only ever data |
| Rate limiting | PASS — inherited; admin endpoints are token-gated |
| Destructive migration | PASS — none; every schema change is additive |

Unresolved **critical** findings: **none**.
Accepted low-severity observations: **two** (§7).

## 2. Authorization

Every new endpoint goes through the pre-existing
`app.admin_auth.require_admin_scope()`, which uses
`secrets.compare_digest`, returns 404 when no admin token is configured at
all (hiding the endpoint's existence), 401 for an unknown token and 403
for a valid token at too low a scope.

| Endpoint group | Scope |
|---|---|
| 12 `GET /admin/intelligence/*` | READ |
| `GET /admin/intelligence/export` | READ |
| `POST /admin/intelligence/quality/reviews` | **OPERATIONS** |

Recording a review is OPERATIONS, not PROMOTION, deliberately: it writes
durable state but **can never change what is live for customers**, so it
must not require the scope that can.

Verified by `tests/test_control_center_v2_31b.py::TestAuthorization`:
every section returns 401 unauthenticated, 401 with a wrong token, 404
when admin auth is unconfigured; the review write returns 403 with READ
scope and 200 with OPERATIONS.

## 3. Privacy of the new surfaces

### What a Control Center response contains

Question text and answer text (both PII-redacted at write time by the
pre-existing `redact_pii()`), a salted 24-hex `client_hash`, an anonymous
`session_id`, opaque correlation ids, intent/workflow labels, an
allowlisted per-product field set, and release identity.

### What it never contains

Verified by an automated assertion over the live response body
(`test_no_identity_or_secret_is_exposed`), not by inspection:

```
"ip"  client_key  x-admin-token  cookie  authorization
openai_api_key  system_prompt  analytics_salt
```

Raw IP is only ever written when the pre-existing
`ANALYTICS_INCLUDE_IP=true` (default false), and the `ip` field is in the
export denylist, so it cannot leave through an export even if a deployment
enables it.

### Reviewer identity

`quality_reviews.jsonl` stores `reviewer_id`, a 16-hex salted hash — never
the reviewer's name. The audit trail can prove two reviews came from the
same reviewer without the log becoming a roster of staff names.
Asserted: submitting `"Jana Novakova"` produces a record containing no
occurrence of `"Jana"`.

### Shadow observations

`relevance_gate_shadow.jsonl` stores the PII-redacted question, the token
lists and a product count. Asserted to contain no client host and no
session id.

## 4. Export security

No export existed at baseline, so every control here is new rather than
retrofitted.

### Formula injection

A spreadsheet treats a cell beginning with `=`, `+`, `-`, `@`, tab or
carriage return as a formula. A customer question is attacker-controlled
text that lands in a cell. Verified end to end: a customer message of
`=cmd|'/c calc'!A1 mate ryzu` was sent through the real `/chat` pipeline
and the resulting CSV row is

```
...,product_search,plain_rice,'=cmd|'/c calc'!A1 mate ryzu,...
```

— quote-prefixed, inert. Asserted for every dangerous prefix, and
asserted *not* to mangle safe values.

The decision is made on the **original** first character, before newline
collapsing. Collapsing first would turn a leading `\r` into a space and
conclude the cell is harmless — true by accident, not by rule.

JSON exports are deliberately **not** quote-prefixed: JSON is not
formula-interpreted, and prefixing would corrupt a machine consumer's data
to defend against a risk it does not have.

### Field denylist

`_FORBIDDEN_FIELDS` — `ip`, `client_key`, `client_id`, `authorization`,
`cookie`, `token`, `secret`, `api_key`, `openai_api_key`,
`analytics_salt`, `password`, `system_prompt`, `prompt`, `reasoning`,
`headers`, `conversation_history`. Any export naming one raises
`ExportError` → HTTP 400. Defence in depth: none of these appears in the
analytics records today, and this makes a future accident fail closed.

### Bounds

Exports are capped at 50 000 rows and report `truncated: true` rather than
cutting off silently. Column sets are explicit per report, so adding a
field to an analytics record never silently widens an export.

## 5. Isolation

### Cross-request provenance leakage

`app/analytics_provenance.py` uses a `ContextVar`, bound per request and
**always** unbound in a `finally`. FastAPI's sync endpoints run on a
pooled worker threadpool, so a leaked value would follow one customer's
language and origin into the next request on that thread — the same class
of contamination V2.9 session isolation exists to prevent.

Asserted directly: `test_scope_unbinds_even_when_the_request_raises`
raises inside the scope and checks the value is gone;
`test_set_language_outside_a_scope_cannot_leak_into_the_default` checks a
stray call cannot write into the process-wide default. The second test
**caught a real bug** in the first implementation, which set the
ContextVar unconditionally.

### Session isolation

Unchanged. `eval/` reports `context contamination rate 0.000` in the
V2.31 run, identical to baseline.

## 6. Untrusted input

Section 45 requires customer questions, imported content and catalog text
to be treated as untrusted data and never as instructions.

| Surface | Treatment |
|---|---|
| Customer question | pattern-matched (markers, tokens, document frequency) and stored as redacted text. Never evaluated, never used to build a query, never concatenated into an instruction by anything V2.31 adds. |
| Catalog text | read-only token source for the relevance gate's document frequency. |
| Knowledge base | read-only; FAQ answers are extracted verbatim by question markers. |
| Admin review text | length-bounded, stored as data, rendered HTML-escaped. |
| Export cell values | sanitised (§4). |

Every value rendered by the Control Center goes through `esc()`; the
dashboard builds no HTML from unescaped server data.

A malicious customer message cannot reach an administrative action:
nothing V2.31 adds is triggered by message content except classification
and logging, and every state-changing endpoint requires an admin scope.

## 7. Accepted low-severity observations

### OBS-1 — `/health` exposes storage mount paths (pre-existing)

`/health` is unauthenticated and includes
`durable_storage.foodland_data_dir` (`/data/foodland-ai-agent`),
`ranking_profile_dir` and `learning_history_dir`.

* **Severity:** low. A container mount path is not a credential and grants
  nothing on its own.
* **Pre-existing:** added by V2.12.1, not by V2.31.
* **Decision:** `/health` left unchanged. Operators rely on these fields
  to verify durability, and Section 12 forbids removing working features
  during an upgrade.
* **What V2.31 did do:** the **new** admin System Health endpoint reports
  durability as **booleans only**, following this project's own stated
  standard for an admin status surface (`app/customer_audit.py::audit_status`
  — "no filesystem paths beyond a boolean existence check"). Asserted by
  `test_system_exposes_no_filesystem_path_or_secret`, which **caught** the
  first implementation passing the full path block through.
* **Recommendation:** if `/health` is ever tightened, keep the booleans
  and drop the absolute paths.

### OBS-2 — `/health` release block is unauthenticated

The new `release` block (app version, short commit, deployment
environment, catalog identity) is served without authentication, like the
rest of `/health`.

* **Severity:** low, and deliberate. It contains no secret, no customer
  data and no path. BASELINE-01 exists precisely because the deployed
  revision was unverifiable; an operator must be able to check it *before*
  holding an admin token, and a monitoring probe must be able to assert on
  it.
* **Mitigation:** the commit is a hash, not a repository URL; no branch
  name, no build log, no environment variables are exposed.

## 8. Not done, and why

| Not done | Reason |
|---|---|
| Configurable retention / purge for the new streams | Section 45 asks for "safe configurable retention". The pre-existing `/admin/analytics/events-purge` (exact session-id match only, `confirm` required) is the project's established mechanism; extending purge to the question and review streams is a data-deletion capability and was left for an explicitly authorized sprint. `PRODUCTION_DATA_DELETION_ALLOWED = FALSE`. |
| Rate limiting on admin endpoints | They are token-gated behind `secrets.compare_digest` and read-only. The pre-existing customer-facing limiter is unchanged. |
| XLSX export | Needs a spreadsheet-writer dependency; reported unavailable with the reason rather than shipping a mislabelled CSV. |
| External alert delivery | `EXTERNAL_NOTIFICATION_ACTIVATION_ALLOWED = FALSE`. |

## 9. Security tests

`tests/test_control_center_v2_31b.py`:

* 24 authorization cases (unauthenticated, wrong token, unconfigured, scope separation)
* identity/secret absence asserted over the live response body
* System Health path and salt absence
* 6 formula-injection cases + safe-value preservation + JSON non-mangling
* restricted-field refusal for 5 denylisted fields
* export bounds and truncation disclosure

`tests/test_analytics_foundation_v2_31a.py`:

* provenance scope isolation, including on exception
* "a client cannot claim an origin without an admin scope"
* "nobody may ever claim to be a real customer"
* unrecognised stored origin degrades to UNKNOWN

`tests/test_support_routing_v2_31c.py`:

* escalation answers contain only the verified support channel
* escalation answers contain no fabricated amount, percentage or deadline

Pre-existing `tests/test_admin_auth.py` (the full scope matrix) remains
green and unmodified.
