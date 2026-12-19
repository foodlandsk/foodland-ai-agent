"""
app/intelligence_alerts.py  -  V2.31h Section 41: alerts and opportunities.

DESIGN RULE: an alert must be falsifiable. Every alert carries the
evidence that produced it, the sample size it was computed from, and the
threshold it crossed, so an operator can disagree with it. An alert that
says "no-result rate is high" without saying "14.2 % of 387, threshold
10 %, over this window" is an opinion, not a signal.

MINIMUM SAMPLE SIZES (Section 41: "Use appropriate minimum sample sizes.
Avoid excessive alerts from low-volume noise."). Every rate-based rule is
gated on a minimum denominator. Below it, the rule returns NOTHING - not
a quiet "ok", and not an alert with a caveat. An alert that fires on 2
out of 3 questions trains an operator to ignore alerts.

NO CAUSAL CLAIMS (Section 40). A release-comparison alert reports that
two periods differ and names both versions. It never says a release
caused the difference: nothing in this data can establish that, and
Section 40 forbids asserting it.

NOT WIRED TO ANY EXTERNAL CHANNEL. `EXTERNAL_NOTIFICATION_ACTIVATION_ALLOWED
= FALSE` in the V2.31 authorization matrix, so alerts are computed and
returned over the authenticated admin API only. There is deliberately no
email, no webhook, no Slack and no scheduler in this module.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any

SEVERITY_CRITICAL = "CRITICAL"
SEVERITY_HIGH = "HIGH"
SEVERITY_MEDIUM = "MEDIUM"
SEVERITY_INFO = "INFO"

# --- Thresholds, every one of them named and justified ---------------------

#: No-result rate that warrants attention. The December 2026 audit
#: reported 14.2 % overall; after ROOT-05 (the hardcoded-zero artifact in
#: the recipe workflow) at least 31 of those 55 no-results were recording
#: artifacts, so the true rate was materially lower. 10 % is set above the
#: corrected rate implied by that audit and below the reported one.
NO_RESULT_RATE_THRESHOLD = 0.10
NO_RESULT_MIN_QUESTIONS = 50

#: Share of questions in a window that produced a backend error.
ERROR_RATE_THRESHOLD = 0.01
ERROR_MIN_QUESTIONS = 50

#: p95 latency ceiling, from the measured baseline p95 of 504 ms
#: (V2_31_BASELINE_AUDIT.md section 2.2) with headroom - a p95 above this
#: is a change in behaviour, not normal variance.
LATENCY_P95_THRESHOLD_MS = 1500.0
LATENCY_MIN_SAMPLES = 30

#: Distinct customers who must have asked for the same absent product
#: before it is called demand rather than one person retrying.
MISSING_PRODUCT_MIN_CLIENTS = 3

#: An intent whose no-result rate is this high, with at least this many
#: questions, is a workflow failure rather than noise.
INTENT_FAILURE_RATE_THRESHOLD = 0.5
INTENT_FAILURE_MIN_QUESTIONS = 10

#: Share of a window's records that may lack provenance before
#: customer-only statistics stop being presentable as measurements.
UNKNOWN_ORIGIN_SHARE_THRESHOLD = 0.2

#: A supported storefront language with fewer than this many questions in
#: a 30-day-or-longer window is reported as coverage-unverified, not as
#: broken: low traffic and no traffic look identical in this data.
LANGUAGE_COVERAGE_MIN_QUESTIONS = 1


@dataclass
class Alert:
    code: str
    severity: str
    title: str
    customer_impact: str
    recommended_investigation: str
    suggested_priority: str
    evidence: dict[str, Any] = field(default_factory=dict)
    sample_size: int | None = None
    affected_version: str | None = None
    frequency: int | None = None

    def as_dict(self) -> dict:
        return asdict(self)


def _rate(numerator: int, denominator: int) -> float | None:
    return (numerator / denominator) if denominator else None


def evaluate(
    *,
    metrics: dict,
    latency: dict,
    intent_rows: list[dict],
    intent_no_results: dict[str, int],
    demand_rows: list[dict],
    language_rows: list[dict],
    provenance: dict,
    app_version: str | None = None,
    window_days: int | None = None,
) -> list[dict]:
    """Produce the alert list for one window.

    Pure: takes already-computed aggregates, returns alerts. No I/O, no
    state, nothing to mock - which is what makes the thresholds above
    directly testable."""
    alerts: list[Alert] = []

    # --- No-result rate ---------------------------------------------------
    questions = int(metrics.get("questions_total") or 0)
    no_results = int(metrics.get("no_result_questions_total") or 0)
    rate = _rate(no_results, questions)
    if questions >= NO_RESULT_MIN_QUESTIONS and rate is not None and rate > NO_RESULT_RATE_THRESHOLD:
        alerts.append(
            Alert(
                code="NO_RESULT_RATE_HIGH",
                severity=SEVERITY_HIGH,
                title=f"No-result rate {rate:.1%} exceeds {NO_RESULT_RATE_THRESHOLD:.0%}",
                customer_impact="Customers are asking questions the assistant answers with nothing.",
                recommended_investigation=(
                    "Open Product Demand and check the classification split: "
                    "EXACT_PRODUCT_NOT_FOUND is an assortment question, "
                    "PRODUCT_EXISTS_SEARCH_FAILED is a retrieval defect."
                ),
                suggested_priority="High - directly lost shopping intent",
                evidence={
                    "no_result_questions": no_results,
                    "questions": questions,
                    "rate": round(rate, 4),
                    "threshold": NO_RESULT_RATE_THRESHOLD,
                },
                sample_size=questions,
                affected_version=app_version,
                frequency=no_results,
            )
        )

    # --- Backend error rate ----------------------------------------------
    errors = int(metrics.get("backend_errors") or 0)
    error_rate = _rate(errors, questions)
    if questions >= ERROR_MIN_QUESTIONS and error_rate is not None and error_rate > ERROR_RATE_THRESHOLD:
        alerts.append(
            Alert(
                code="BACKEND_ERROR_RATE_HIGH",
                severity=SEVERITY_CRITICAL,
                title=f"Backend error rate {error_rate:.2%} exceeds {ERROR_RATE_THRESHOLD:.0%}",
                customer_impact="Some customers received a technical failure instead of an answer.",
                recommended_investigation="Inspect backend_errors.jsonl for the dominant error category.",
                suggested_priority="Critical - reliability",
                evidence={"backend_errors": errors, "questions": questions, "threshold": ERROR_RATE_THRESHOLD},
                sample_size=questions,
                affected_version=app_version,
                frequency=errors,
            )
        )

    # --- Latency -----------------------------------------------------------
    p95 = (latency.get("p95_ms") or {}).get("value")
    samples = int(latency.get("sample_size") or 0)
    if samples >= LATENCY_MIN_SAMPLES and isinstance(p95, (int, float)) and p95 > LATENCY_P95_THRESHOLD_MS:
        alerts.append(
            Alert(
                code="LATENCY_P95_HIGH",
                severity=SEVERITY_MEDIUM,
                title=f"p95 latency {p95:.0f} ms exceeds {LATENCY_P95_THRESHOLD_MS:.0f} ms",
                customer_impact="The slowest one in twenty answers takes noticeably long to arrive.",
                recommended_investigation="Compare against the release baseline p95 of 504 ms and check feed-refresh timing.",
                suggested_priority="Medium - experience",
                evidence={"p95_ms": p95, "threshold_ms": LATENCY_P95_THRESHOLD_MS},
                sample_size=samples,
                affected_version=app_version,
            )
        )

    # --- Per-intent workflow failure --------------------------------------
    for row in intent_rows:
        intent = str(row.get("intent") or "")
        count = int(row.get("count") or 0)
        failed = int(intent_no_results.get(intent, 0))
        intent_rate = _rate(failed, count)
        if count < INTENT_FAILURE_MIN_QUESTIONS or intent_rate is None:
            continue
        if intent_rate > INTENT_FAILURE_RATE_THRESHOLD:
            alerts.append(
                Alert(
                    code="INTENT_NO_RESULT_RATE_HIGH",
                    severity=SEVERITY_HIGH,
                    title=f"Intent '{intent}' returns nothing for {intent_rate:.0%} of its questions",
                    customer_impact=f"Customers whose question routes to {intent} are usually not helped.",
                    recommended_investigation=(
                        "Check whether this is a genuine workflow failure or a recording defect: "
                        "a hardcoded matches_count was exactly this symptom for recipe_to_products "
                        "before V2.31a (ROOT-05)."
                    ),
                    suggested_priority="High - one workflow is failing systematically",
                    evidence={"intent": intent, "questions": count, "no_results": failed, "rate": round(intent_rate, 4)},
                    sample_size=count,
                    affected_version=app_version,
                    frequency=failed,
                )
            )

    # --- Emerging missing-product demand ----------------------------------
    for row in demand_rows:
        if int(row.get("distinct_clients") or 0) < MISSING_PRODUCT_MIN_CLIENTS:
            continue
        if row.get("classification") != "EXACT_PRODUCT_NOT_FOUND":
            continue
        alerts.append(
            Alert(
                code="MISSING_PRODUCT_DEMAND",
                severity=SEVERITY_MEDIUM,
                title=f"{row['distinct_clients']} customers asked for something not in the catalog",
                customer_impact=f"Repeated demand for: {row.get('example_question')}",
                recommended_investigation=(
                    "Confirm against the live catalog before treating this as an assortment gap - "
                    "the evaluation fixture is a snapshot and may lag production."
                ),
                suggested_priority="Medium - assortment opportunity",
                evidence={
                    "example_question": row.get("example_question"),
                    "distinct_clients": row.get("distinct_clients"),
                    "question_count": row.get("question_count"),
                    "catalog_evidence": row.get("catalog_evidence"),
                },
                sample_size=int(row.get("question_count") or 0),
                affected_version=app_version,
                frequency=int(row.get("question_count") or 0),
            )
        )

    # --- Provenance reliability -------------------------------------------
    unknown_share = provenance.get("unknown_origin_share")
    if isinstance(unknown_share, (int, float)) and unknown_share > UNKNOWN_ORIGIN_SHARE_THRESHOLD:
        alerts.append(
            Alert(
                code="PROVENANCE_INCOMPLETE",
                severity=SEVERITY_MEDIUM,
                title=f"{unknown_share:.0%} of records in this window have no traffic provenance",
                customer_impact="None directly - but customer-only metrics for this window are a lower bound, not a measurement.",
                recommended_investigation=(
                    "Expected for any window that reaches back before the V2.31a schema. "
                    "Narrow the window, or read the raw-traffic view instead of the customer view."
                ),
                suggested_priority="Informational - reporting reliability",
                evidence={
                    "unknown_origin": provenance.get("unknown_origin"),
                    "total_records": provenance.get("total_records"),
                    "threshold": UNKNOWN_ORIGIN_SHARE_THRESHOLD,
                },
                sample_size=int(provenance.get("total_records") or 0),
                affected_version=app_version,
            )
        )

    # --- Analytics collection interruption --------------------------------
    if questions == 0:
        alerts.append(
            Alert(
                code="NO_ANALYTICS_IN_WINDOW",
                severity=SEVERITY_HIGH,
                title="No question records at all in this window",
                customer_impact="Unknown - this may be an outage of analytics collection rather than of traffic.",
                recommended_investigation=(
                    "Check System Health: durable storage configuration, the analytics log path, "
                    "and whether the service was redeployed with an unmounted volume."
                ),
                suggested_priority="High - we are blind, not necessarily broken",
                evidence={"questions": 0, "window_days": window_days},
                sample_size=0,
                affected_version=app_version,
            )
        )

    # --- Language coverage --------------------------------------------------
    if (window_days or 0) >= 30:
        silent = [
            row["language"]
            for row in language_rows
            if row.get("instrumented")
            and not row.get("unsupported_language")
            and int(row.get("questions") or 0) < LANGUAGE_COVERAGE_MIN_QUESTIONS
        ]
        if silent and questions >= NO_RESULT_MIN_QUESTIONS:
            alerts.append(
                Alert(
                    code="LANGUAGE_COVERAGE_UNVERIFIED",
                    severity=SEVERITY_INFO,
                    title=f"No questions recorded for: {', '.join(silent)}",
                    customer_impact="Unknown - no traffic and no coverage look identical in this data.",
                    recommended_investigation=(
                        "Confirm the widget is deployed on those storefronts before concluding the "
                        "language is unsupported."
                    ),
                    suggested_priority="Informational - multilingual coverage",
                    evidence={"languages_without_questions": silent, "window_days": window_days},
                    sample_size=questions,
                    affected_version=app_version,
                )
            )

    severity_rank = {SEVERITY_CRITICAL: 0, SEVERITY_HIGH: 1, SEVERITY_MEDIUM: 2, SEVERITY_INFO: 3}
    alerts.sort(key=lambda a: (severity_rank.get(a.severity, 9), a.code))
    return [alert.as_dict() for alert in alerts]
