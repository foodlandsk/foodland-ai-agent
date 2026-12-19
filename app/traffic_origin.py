"""
app/traffic_origin.py  -  V2.31a Section 8: canonical traffic-origin
classification.

WHY THIS EXISTS (docs/v2_31/V2_31_BASELINE_AUDIT.md, ROOT-04). The
December 2026 production audit could not separate real customers from
development, evaluation and smoke-test traffic, and the baseline audit
confirmed why at the schema level: `events.jsonl` has carried
`execution_context` since V2.15d.3, but `question_analytics.jsonl` - the
stream every headline metric (total questions, unique clients, sessions,
no-result rate, intent distribution) is computed from - has never carried
any provenance field at all.

RELATIONSHIP TO app/execution_context.py. That module already owns the
*declaration* of why `_chat_impl()` is running (CUSTOMER / EVALUATION /
LEARNING / SHADOW / ADMIN_TEST) and is load-bearing throughout the
codebase. This module does NOT replace it and does not introduce a second
mode system - Section 8's seven labels are a *reporting* vocabulary
derived from that one declaration plus trusted server-side deployment
context. One direction only: ExecutionMode -> TrafficOrigin.

TRUST MODEL. A traffic origin is NEVER taken from an unauthenticated
client. The only inputs are:
  - the server-resolved ExecutionContext (already not client-controlled),
  - FOODLAND_DEPLOYMENT_ENV, a server-side environment variable,
  - an optional `declared_origin`, honoured ONLY when the caller
    presented a valid admin token (an authenticated operator declaring
    "this is a production smoke check" is exactly the "authenticated
    metadata" Section 8 permits), and only for the three labels an
    operator can legitimately claim.

THE UNKNOWN RULE, which the rest of this release depends on: a record
that carries no provenance is UNKNOWN_ORIGIN, never REAL_CUSTOMER.
Section 8 states this directly ("Never assume unknown historical records
are real customers"). Every pre-V2.31 `question_analytics.jsonl` row is
therefore UNKNOWN_ORIGIN - which is honest, and is why the Control Center
shows a provenance banner instead of quietly reporting those rows as
customers.

WHAT THIS MODULE DOES NOT DO. It does not change ranking, learning
eligibility, or which records get written. `app/behavioral.py` keeps
reading exactly the records it read before (see
V2_31_CUSTOMER_INTELLIGENCE_REPORT.md section "historical ranking
contamination") - assessing contamination is in scope for V2.31,
retroactively re-weighting or resetting it is explicitly not.
"""
from __future__ import annotations

import os

from app.execution_context import ExecutionContext, ExecutionMode

REAL_CUSTOMER = "REAL_CUSTOMER"
ADMIN_TEST = "ADMIN_TEST"
DEVELOPMENT_TEST = "DEVELOPMENT_TEST"
GOLDEN_EVALUATION = "GOLDEN_EVALUATION"
PRODUCTION_SMOKE = "PRODUCTION_SMOKE"
AUTOMATED_TRAFFIC = "AUTOMATED_TRAFFIC"
UNKNOWN_ORIGIN = "UNKNOWN_ORIGIN"

TRAFFIC_ORIGINS: tuple[str, ...] = (
    REAL_CUSTOMER,
    ADMIN_TEST,
    DEVELOPMENT_TEST,
    GOLDEN_EVALUATION,
    PRODUCTION_SMOKE,
    AUTOMATED_TRAFFIC,
    UNKNOWN_ORIGIN,
)

#: Origins that represent genuine end-user shopping behaviour. The ONLY
#: set that may back a "confirmed customer" metric.
CONFIRMED_CUSTOMER_ORIGINS: frozenset[str] = frozenset({REAL_CUSTOMER})

#: Deliberate, operator- or harness-generated traffic.
TEST_ORIGINS: frozenset[str] = frozenset(
    {ADMIN_TEST, DEVELOPMENT_TEST, GOLDEN_EVALUATION, PRODUCTION_SMOKE}
)

#: Machine traffic that is neither a customer nor a deliberate test.
AUTOMATED_ORIGINS: frozenset[str] = frozenset({AUTOMATED_TRAFFIC})

#: Records whose provenance cannot be established. Never counted as
#: customers, never counted as tests - reported as their own category so
#: the size of the uncertainty stays visible.
UNKNOWN_ORIGINS: frozenset[str] = frozenset({UNKNOWN_ORIGIN})

#: The only origins an authenticated admin caller may declare for itself.
#: REAL_CUSTOMER is deliberately absent: nobody may ever *claim* to be a
#: customer, that label is only ever derived.
ADMIN_DECLARABLE_ORIGINS: frozenset[str] = frozenset(
    {ADMIN_TEST, PRODUCTION_SMOKE, DEVELOPMENT_TEST}
)

ENV_PRODUCTION = "production"
ENV_STAGING = "staging"
ENV_DEVELOPMENT = "development"

_DEPLOYMENT_ENV_VAR = "FOODLAND_DEPLOYMENT_ENV"


def deployment_env() -> str:
    """Which deployment this process believes it is.

    Resolution order: explicit `FOODLAND_DEPLOYMENT_ENV` > Railway's own
    `RAILWAY_ENVIRONMENT_NAME` (set automatically on every Railway
    service, so production classifies correctly with no new configuration
    at all) > `development`.

    Defaulting to `development` rather than `production` is the safe
    direction: an unconfigured host under-claims real-customer traffic
    instead of over-claiming it, and over-claiming is the failure mode
    that corrupted the December audit.
    """
    explicit = os.getenv(_DEPLOYMENT_ENV_VAR, "").strip().lower()
    if explicit:
        return explicit
    railway = os.getenv("RAILWAY_ENVIRONMENT_NAME", "").strip().lower()
    if railway:
        return railway
    return ENV_DEVELOPMENT


def is_production_env() -> bool:
    return deployment_env() == ENV_PRODUCTION


def classify(
    execution_context: ExecutionContext | None,
    *,
    admin_scope: str | None = None,
    declared_origin: str | None = None,
    env: str | None = None,
) -> str:
    """The canonical origin for a request that is happening right now.

    `admin_scope` is the scope `app.admin_auth.require_admin_scope()`
    actually granted - not a claim, a verified result. `declared_origin`
    is only consulted when that scope is present.
    """
    resolved_env = (env or deployment_env()).lower()

    if declared_origin:
        candidate = str(declared_origin).strip().upper()
        if admin_scope and candidate in ADMIN_DECLARABLE_ORIGINS:
            return candidate
        # An unauthenticated or out-of-vocabulary claim is not an error
        # the customer should see - it is simply ignored, and the derived
        # classification below stands. Silently trusting it is the one
        # thing Section 8 forbids outright.

    if execution_context is None:
        return UNKNOWN_ORIGIN

    mode = execution_context.mode
    if mode is ExecutionMode.CUSTOMER:
        # Identical code paths, different meaning: a /chat request against
        # a developer machine or a staging service is a DEVELOPMENT_TEST
        # no matter that the pipeline treated it as customer traffic.
        return REAL_CUSTOMER if resolved_env == ENV_PRODUCTION else DEVELOPMENT_TEST
    if mode is ExecutionMode.ADMIN_TEST:
        # An admin smoke check executed against the production service is
        # reported as PRODUCTION_SMOKE so it can be excluded from customer
        # metrics while staying distinguishable from a developer's local
        # admin poking, which is plain ADMIN_TEST.
        return PRODUCTION_SMOKE if resolved_env == ENV_PRODUCTION else ADMIN_TEST
    if mode is ExecutionMode.EVALUATION:
        return GOLDEN_EVALUATION
    if mode in (ExecutionMode.LEARNING, ExecutionMode.SHADOW):
        return AUTOMATED_TRAFFIC
    return UNKNOWN_ORIGIN


def classify_record(record: dict) -> str:
    """The origin of an ALREADY-PERSISTED record, for every analytics
    reader.

    Precedence:
      1. `traffic_origin` - written by V2.31a and later. Authoritative.
      2. `execution_context` - written by V2.15d.3 and later on
         `events.jsonl`. Mapped through the same table as live traffic,
         but WITHOUT the deployment-environment refinement: a historical
         record carries no evidence of which environment produced it, so
         CUSTOMER maps to REAL_CUSTOMER here (that is what the record
         asserts) and ADMIN_TEST maps to ADMIN_TEST.
      3. Nothing -> UNKNOWN_ORIGIN.

    Step 3 is the whole point. Pre-V2.31 question-analytics rows have no
    provenance whatsoever, and the earlier convention of treating a
    missing `execution_context` as CUSTOMER (see `log_event()`'s
    `learning_eligible` default) is precisely what made the December
    audit's "unique clients" figure unverifiable.
    """
    if not isinstance(record, dict):
        return UNKNOWN_ORIGIN

    stored = record.get("traffic_origin")
    if stored:
        candidate = str(stored).strip().upper()
        if candidate in TRAFFIC_ORIGINS:
            return candidate
        return UNKNOWN_ORIGIN

    legacy_mode = record.get("execution_context")
    if legacy_mode:
        mode_name = str(legacy_mode).strip().upper()
        if mode_name == ExecutionMode.CUSTOMER.value:
            return REAL_CUSTOMER
        if mode_name == ExecutionMode.ADMIN_TEST.value:
            return ADMIN_TEST
        if mode_name == ExecutionMode.EVALUATION.value:
            return GOLDEN_EVALUATION
        if mode_name in (ExecutionMode.LEARNING.value, ExecutionMode.SHADOW.value):
            return AUTOMATED_TRAFFIC

    return UNKNOWN_ORIGIN


def is_confirmed_customer(record: dict) -> bool:
    return classify_record(record) in CONFIRMED_CUSTOMER_ORIGINS


def filter_by_origins(records: list[dict], origins: frozenset[str] | set[str] | None) -> list[dict]:
    """Keep only records whose classified origin is in `origins`.
    `None` means "every origin" (the raw-traffic view), which is a
    deliberate, explicitly-requested choice in the API rather than the
    default."""
    if origins is None:
        return list(records)
    return [r for r in records if classify_record(r) in origins]


def origin_breakdown(records: list[dict]) -> dict[str, int]:
    """Counts per origin, with every canonical label present (zeros
    included). A zero that is shown is information; a label that is
    missing from the response looks like a bug in the dashboard."""
    counts = {origin: 0 for origin in TRAFFIC_ORIGINS}
    for record in records:
        counts[classify_record(record)] += 1
    return counts


def provenance_summary(records: list[dict]) -> dict:
    """Everything the Control Center needs to decide whether it is allowed
    to present a number as a customer metric at all.

    `customer_only_reliable` is False whenever any record in the window
    lacks provenance: with unknown-origin rows present, a "confirmed
    customer" figure is a lower bound, not a measurement, and the UI must
    say so (Section 14: "Clearly display when provenance prevents reliable
    customer-only statistics").
    """
    counts = origin_breakdown(records)
    total = len(records)
    unknown = counts[UNKNOWN_ORIGIN]
    confirmed = sum(counts[o] for o in CONFIRMED_CUSTOMER_ORIGINS)
    tests = sum(counts[o] for o in TEST_ORIGINS)
    automated = sum(counts[o] for o in AUTOMATED_ORIGINS)
    return {
        "total_records": total,
        "confirmed_customer": confirmed,
        "test_traffic": tests,
        "automated_traffic": automated,
        "unknown_origin": unknown,
        "unknown_origin_share": (unknown / total) if total else None,
        "customer_only_reliable": total > 0 and unknown == 0,
        "by_origin": counts,
    }
