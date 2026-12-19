"""
app/quality_review.py  -  V2.31b Section 17: the AI Quality Center's
review store.

WHAT IT RECORDS. One append-only review decision per reviewed
interaction: a classification, a severity, the evidence the reviewer
relied on, a recommended correction, and who recorded it. Append-only
rather than mutable so the audit trail Section 17 requires is structural:
a later decision supersedes an earlier one, it never erases it.

THE HARD BOUNDARY (Section 17, Section 42). A review NEVER changes
production behaviour. Nothing in this module writes to the catalog, the
knowledge base, a ranking profile or a prompt; nothing here is read by
any customer-facing code path. A review is an observation an operator
recorded, and turning one into a change is a separate, human, authorised
act. That is also why `AUTO_PROMOTION` stays out of this module
entirely - "do not create an uncontrolled self-modifying AI system".

AUTOMATIC SIGNAL vs HUMAN VERDICT. Section 17 requires these to stay
separate, so they are separate functions with separate vocabularies:
`automatic_signals()` derives machine-observable facts (no result,
backend error, missing answer record) and may never emit a judgement like
HALLUCINATION; `record_review()` stores a human's verdict and is the only
thing that can. In particular HALLUCINATION is not in the automatic
vocabulary at all - Section 17: "Do not label an answer as hallucinated
without supporting evidence", and no automatic check in this codebase can
produce that evidence.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import time
from pathlib import Path
from typing import Any

from app.storage_paths import resolve_path

logger = logging.getLogger(__name__)

_LOG_ENV_VAR = "QUALITY_REVIEW_LOG_PATH"
_LOG_FILENAME = "quality_reviews.jsonl"

# --- Human review vocabulary (Section 17) ---------------------------------
CORRECT = "CORRECT"
PARTIALLY_CORRECT = "PARTIALLY_CORRECT"
WRONG_PRODUCT = "WRONG_PRODUCT"
WRONG_INTENT = "WRONG_INTENT"
INCOMPLETE = "INCOMPLETE"
NO_ANSWER = "NO_ANSWER"
HALLUCINATION = "HALLUCINATION"
CATALOG_GAP = "CATALOG_GAP"
KNOWLEDGE_GAP = "KNOWLEDGE_GAP"
TECHNICAL_ERROR = "TECHNICAL_ERROR"
UNVERIFIABLE = "UNVERIFIABLE"

QUALITY_CLASSIFICATIONS: tuple[str, ...] = (
    CORRECT,
    PARTIALLY_CORRECT,
    WRONG_PRODUCT,
    WRONG_INTENT,
    INCOMPLETE,
    NO_ANSWER,
    HALLUCINATION,
    CATALOG_GAP,
    KNOWLEDGE_GAP,
    TECHNICAL_ERROR,
    UNVERIFIABLE,
)

#: Classifications a human reviewer must support with evidence before the
#: store will accept them. These are the three that accuse the system of
#: saying something untrue or of a specific concrete fault, and an
#: unsupported accusation is worse than no review at all.
EVIDENCE_REQUIRED: frozenset[str] = frozenset({HALLUCINATION, WRONG_PRODUCT, TECHNICAL_ERROR})

SEVERITY_CRITICAL = "CRITICAL"
SEVERITY_HIGH = "HIGH"
SEVERITY_MEDIUM = "MEDIUM"
SEVERITY_LOW = "LOW"
SEVERITIES: tuple[str, ...] = (SEVERITY_CRITICAL, SEVERITY_HIGH, SEVERITY_MEDIUM, SEVERITY_LOW)

REVIEW_OPEN = "OPEN"
REVIEW_CONFIRMED = "CONFIRMED"
REVIEW_REJECTED = "REJECTED"
REVIEW_FIXED = "FIXED"
REVIEW_STATUSES: tuple[str, ...] = (REVIEW_OPEN, REVIEW_CONFIRMED, REVIEW_REJECTED, REVIEW_FIXED)

# --- Automatic signal vocabulary (deliberately narrow) --------------------
SIGNAL_NO_RESULT = "SIGNAL_NO_RESULT"
SIGNAL_ANSWER_NOT_RECORDED = "SIGNAL_ANSWER_NOT_RECORDED"
SIGNAL_BACKEND_ERROR = "SIGNAL_BACKEND_ERROR"
SIGNAL_HIGH_LATENCY = "SIGNAL_HIGH_LATENCY"
SIGNAL_NEGATIVE_FEEDBACK = "SIGNAL_NEGATIVE_FEEDBACK"
SIGNAL_UNKNOWN_INTENT = "SIGNAL_UNKNOWN_INTENT"

AUTOMATIC_SIGNALS: tuple[str, ...] = (
    SIGNAL_NO_RESULT,
    SIGNAL_ANSWER_NOT_RECORDED,
    SIGNAL_BACKEND_ERROR,
    SIGNAL_HIGH_LATENCY,
    SIGNAL_NEGATIVE_FEEDBACK,
    SIGNAL_UNKNOWN_INTENT,
)

#: A turn slower than this is flagged for a look. Chosen from the measured
#: baseline p99 of 1084 ms (docs/v2_31/V2_31_BASELINE_AUDIT.md section
#: 2.2), rounded up - not from a round number picked for looking tidy.
HIGH_LATENCY_MS = 2000.0


class QualityReviewError(ValueError):
    """Rejected review input. Surfaced to the operator as HTTP 400 so a
    malformed review is never silently stored in a weaker form."""


def _log_path() -> Path:
    return resolve_path(_LOG_ENV_VAR, _LOG_FILENAME)


def _reviewer_id(reviewer: str) -> str:
    """Section 17 allows a "reviewer identity or authorized pseudonymous
    identifier". A salted hash is stored rather than the raw name, so the
    audit trail can prove two reviews came from the same reviewer without
    the review log itself becoming a roster of staff names. The same
    salted-hash pattern the rest of this codebase already uses."""
    salt = os.getenv("ANALYTICS_SALT", "")
    return hashlib.sha256(f"{salt}:reviewer:{reviewer.strip().lower()}".encode()).hexdigest()[:16]


def _bounded(value: Any, limit: int) -> str:
    return str(value or "").strip()[:limit]


def record_review(
    *,
    interaction_id: str,
    classification: str,
    severity: str,
    reviewer: str,
    problem_description: str = "",
    evidence: str = "",
    recommended_correction: str = "",
    related_faq: str = "",
    related_products: list[str] | None = None,
    affected_version: str = "",
    review_status: str = REVIEW_CONFIRMED,
    regression_candidate: bool = False,
) -> dict:
    """Append one human review decision. Returns the stored record.

    Validation is strict and fails loudly: an unknown classification,
    severity or status is rejected rather than coerced, and the three
    accusatory classifications require evidence text."""
    interaction = _bounded(interaction_id, 64)
    if not interaction:
        raise QualityReviewError("interaction_id is required - a review must point at a real turn")
    classification = str(classification or "").strip().upper()
    if classification not in QUALITY_CLASSIFICATIONS:
        raise QualityReviewError(
            f"unknown classification {classification!r}; expected one of {', '.join(QUALITY_CLASSIFICATIONS)}"
        )
    severity = str(severity or "").strip().upper()
    if severity not in SEVERITIES:
        raise QualityReviewError(f"unknown severity {severity!r}; expected one of {', '.join(SEVERITIES)}")
    review_status = str(review_status or "").strip().upper()
    if review_status not in REVIEW_STATUSES:
        raise QualityReviewError(
            f"unknown review_status {review_status!r}; expected one of {', '.join(REVIEW_STATUSES)}"
        )
    if not str(reviewer or "").strip():
        raise QualityReviewError("reviewer is required - an unattributed review has no audit value")
    if classification in EVIDENCE_REQUIRED and not str(evidence or "").strip():
        raise QualityReviewError(
            f"{classification} requires supporting evidence (Section 17: never label an answer "
            "as hallucinated, wrong or broken without it)"
        )

    record = {
        "ts": int(time.time()),
        "interaction_id": interaction,
        "classification": classification,
        "severity": severity,
        "review_status": review_status,
        "problem_description": _bounded(problem_description, 2000),
        "evidence": _bounded(evidence, 4000),
        "recommended_correction": _bounded(recommended_correction, 2000),
        "related_faq": _bounded(related_faq, 200),
        "related_products": [_bounded(p, 64) for p in (related_products or [])][:50],
        "affected_version": _bounded(affected_version, 64),
        "regression_candidate": bool(regression_candidate),
        "reviewer_id": _reviewer_id(reviewer),
        "source": "HUMAN_REVIEW",
    }
    path = _log_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(record, ensure_ascii=False) + "\n")
    return record


def read_reviews() -> list[dict]:
    """Every stored review, oldest first. Small by construction - one row
    per reviewed turn, written by hand."""
    path = _log_path()
    if not path.exists():
        return []
    reviews: list[dict] = []
    try:
        with path.open("r", encoding="utf-8") as handle:
            for line in handle:
                line = line.strip()
                if not line:
                    continue
                try:
                    record = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if isinstance(record, dict):
                    reviews.append(record)
    except Exception:
        logger.warning("Failed to read quality review log", exc_info=True)
        return reviews
    return reviews


def latest_by_interaction(reviews: list[dict] | None = None) -> dict[str, dict]:
    """The CURRENT verdict per interaction: the most recent review wins,
    while every superseded decision stays in the log. `history_count`
    tells an operator a verdict was revised without them having to read
    the raw file."""
    rows = read_reviews() if reviews is None else reviews
    latest: dict[str, dict] = {}
    counts: dict[str, int] = {}
    for review in sorted(rows, key=lambda r: int(r.get("ts") or 0)):
        key = str(review.get("interaction_id") or "")
        if not key:
            continue
        latest[key] = review
        counts[key] = counts.get(key, 0) + 1
    for key, review in latest.items():
        review["history_count"] = counts.get(key, 1)
    return latest


def automatic_signals(
    *,
    question: dict,
    audit_turn: dict | None,
    is_no_result: bool,
    feedback_ratings: list[int] | None = None,
    had_backend_error: bool = False,
) -> list[str]:
    """Machine-observable facts about one turn.

    Deliberately NOT a judgement. Every entry is something the data
    literally states; none of them asserts that an answer was wrong, and
    HALLUCINATION is not in this vocabulary at all because no automatic
    check in this codebase can produce the evidence Section 17 requires
    for it."""
    signals: list[str] = []
    if is_no_result:
        signals.append(SIGNAL_NO_RESULT)
    if audit_turn is None:
        signals.append(SIGNAL_ANSWER_NOT_RECORDED)
    if had_backend_error:
        signals.append(SIGNAL_BACKEND_ERROR)
    latency = (audit_turn or {}).get("latency_ms")
    if isinstance(latency, (int, float)) and float(latency) > HIGH_LATENCY_MS:
        signals.append(SIGNAL_HIGH_LATENCY)
    if any(rating < 0 for rating in (feedback_ratings or [])):
        signals.append(SIGNAL_NEGATIVE_FEEDBACK)
    if str(question.get("intent") or "") == "unknown":
        signals.append(SIGNAL_UNKNOWN_INTENT)
    return signals


def review_summary(reviews: list[dict]) -> dict:
    """Counts for the AI Quality Center header. Human verdicts only -
    automatic signals are counted separately by the caller, because
    adding the two together would present machine observations as
    reviewed findings."""
    by_classification = {name: 0 for name in QUALITY_CLASSIFICATIONS}
    by_severity = {name: 0 for name in SEVERITIES}
    by_status = {name: 0 for name in REVIEW_STATUSES}
    regression_candidates = 0
    for review in reviews:
        classification = str(review.get("classification") or "")
        if classification in by_classification:
            by_classification[classification] += 1
        severity = str(review.get("severity") or "")
        if severity in by_severity:
            by_severity[severity] += 1
        status = str(review.get("review_status") or "")
        if status in by_status:
            by_status[status] += 1
        if review.get("regression_candidate"):
            regression_candidates += 1
    return {
        "reviews_total": len(reviews),
        "by_classification": by_classification,
        "by_severity": by_severity,
        "by_review_status": by_status,
        "regression_candidates": regression_candidates,
        "source": "HUMAN_REVIEW",
    }
