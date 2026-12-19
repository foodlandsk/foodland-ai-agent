"""
app/customer_intelligence.py  -  V2.31b: the aggregation layer behind the
Foodland AI Control Center.

WHAT THIS IS. One place that turns the analytics streams this project
already writes into the sections Section 13 names, under ONE window
definition (`app.analytics_window`) and ONE provenance definition
(`app.traffic_origin`). Every section in the Control Center is computed
here, so two sections of the same screen can no longer disagree about
what "last 7 days" or "a customer" means - which is exactly what ROOT-01
and ROOT-04 were.

WHAT THIS IS NOT. Not a second analytics store, not a second event
system, not a second search/ranking implementation. It READS:

  question_analytics.jsonl      - every customer question (app.main.log_question)
  events.jsonl                  - engagement (app.main.log_event)
  customer_audit.jsonl          - the actual customer-visible answers
  backend_errors.jsonl          - backend failures
  recommendation_decisions.jsonl- per-decision evidence

...and joins them on `interaction_id`, the correlation id V2.15b already
mints once per /chat request. That join is why V2.31a threaded
`interaction_id` through the seven handlers that were missing it: without
it a FAQ question could not be matched to the answer the customer
actually saw.

THREE RULES THIS MODULE NEVER BREAKS
  1. A metric with no data is `None` plus an explicit reason, never 0.
     "0 % click-through on 0 impressions" is not a measurement
     (Section 15).
  2. Every rate ships its denominator. A share without its base is how
     the December audit's 14.2 % no-result rate became unfalsifiable.
  3. A record with no provenance is never counted as a customer. The
     response always carries `provenance` so the UI can say so
     (Section 14).

PERFORMANCE. These are JSONL scans, one pass per stream per request,
bounded by the resolved window and by `MAX_SCAN_RECORDS`. Nothing here is
reachable from a customer-facing request path, no OpenAI call is made,
and no embedding is computed (Section 44).
"""
from __future__ import annotations

import json
import logging
import re
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any
from collections.abc import Callable, Iterable

from app import analytics_events as events_model
from app.analytics_time import local_date
from app.analytics_window import ReportingWindow, previous_window
from app.traffic_origin import (
    CONFIRMED_CUSTOMER_ORIGINS,
    TRAFFIC_ORIGINS,
    classify_record,
    filter_by_origins,
    provenance_summary,
)

logger = logging.getLogger(__name__)

#: Hard ceiling on how many records a single report will hold in memory,
#: independent of the window. A ten-year `period=all` report on a busy
#: service must degrade into "truncated, here is what we have" rather than
#: into an unbounded allocation (Section 44: bounded reporting queries).
MAX_SCAN_RECORDS = 200_000


def read_window(path: Path, window: ReportingWindow, *, limit: int = MAX_SCAN_RECORDS) -> tuple[list[dict], bool]:
    """Stream one JSONL file and keep the records inside `window`.

    Returns `(records, truncated)`. Reads newest-last (file order) and
    stops once `limit` in-window records are held, reporting truncation
    rather than silently cutting the data off - a truncated report that
    says so is usable; one that does not is misleading.

    A corrupt line is skipped, never fatal: one bad row must not take the
    whole Control Center offline (the same rule
    `app/customer_audit.py::_read_turns` already follows)."""
    if not path.exists():
        return [], False
    records: list[dict] = []
    truncated = False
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
                if not isinstance(record, dict):
                    continue
                if not window.contains(record.get("ts")):
                    continue
                if len(records) >= limit:
                    truncated = True
                    break
                records.append(record)
    except Exception:
        logger.warning("Failed to read analytics stream %s", path, exc_info=True)
        return records, truncated
    return records, truncated


def _ratio(numerator: int, denominator: int) -> float | None:
    """A rate, or None when there is no denominator. Never 0.0 for an
    empty base."""
    return round(numerator / denominator, 4) if denominator else None


def _unavailable(reason: str) -> dict:
    """The canonical shape for a metric that genuinely cannot be
    computed in this build. Rendered as "unavailable" by the UI."""
    return {"available": False, "value": None, "reason": reason}


def _available(value: Any, **extra: Any) -> dict:
    return {"available": True, "value": value, **extra}


# --------------------------------------------------------------------------
# Section 15 - Executive Overview
# --------------------------------------------------------------------------

def question_metrics(
    questions: list[dict],
    errors: list[dict],
    *,
    is_no_result: Callable[[dict], bool],
) -> dict:
    """Headline question metrics with explicit denominators.

    `is_no_result` is injected rather than imported so this module stays
    importable without `app.main` (which loads the catalog and warms
    search indexes) - the same deferred-dependency discipline
    `app/customer_audit.py` documents."""
    confirmed = filter_by_origins(questions, CONFIRMED_CUSTOMER_ORIGINS)
    no_results = [q for q in questions if is_no_result(q)]
    confirmed_no_results = [q for q in confirmed if is_no_result(q)]

    def identities(records: Iterable[dict], field: str) -> int:
        return len({r.get(field) for r in records if r.get(field)})

    return {
        "questions_total": len(questions),
        "questions_confirmed_customer": len(confirmed),
        "unique_clients_total": identities(questions, "client_hash"),
        "unique_clients_confirmed_customer": identities(confirmed, "client_hash"),
        "sessions_total": identities(questions, "session_id"),
        "sessions_confirmed_customer": identities(confirmed, "session_id"),
        # A conversation is a session in this data model: no discrete
        # conversation_started event exists (see
        # app.analytics_events.UNINSTRUMENTED_EVENTS), so conversations
        # are reported as session-derived rather than as a separate,
        # independently-measured figure.
        "conversations_basis": "session_id",
        "no_result_questions_total": len(no_results),
        "no_result_questions_confirmed_customer": len(confirmed_no_results),
        "no_result_rate_total": _ratio(len(no_results), len(questions)),
        "no_result_rate_total_denominator": len(questions),
        "no_result_rate_confirmed_customer": _ratio(len(confirmed_no_results), len(confirmed)),
        "no_result_rate_confirmed_customer_denominator": len(confirmed),
        "unknown_intent_questions": sum(1 for q in questions if str(q.get("intent") or "") == "unknown"),
        "backend_errors": len(errors),
    }


def latency_metrics(turns: list[dict]) -> dict:
    """p50/p95 and mean response latency from the conversation audit
    stream, which is the only stream that records per-turn latency.

    Reported as unavailable - not as zero - when no turn in the window
    carries a latency, which is the case for any window that predates
    V2.17.1."""
    samples = sorted(
        float(t["latency_ms"]) for t in turns if isinstance(t.get("latency_ms"), (int, float))
    )
    if not samples:
        return {
            "sample_size": 0,
            "mean_ms": _unavailable("no recorded latency in this window"),
            "median_ms": _unavailable("no recorded latency in this window"),
            "p95_ms": _unavailable("no recorded latency in this window"),
        }

    def percentile(p: float) -> float:
        # Nearest-rank: for small samples this is the honest reading, and
        # it never interpolates a value that was not observed.
        index = max(0, min(len(samples) - 1, int(round(p * (len(samples) - 1)))))
        return round(samples[index], 1)

    return {
        "sample_size": len(samples),
        "mean_ms": _available(round(sum(samples) / len(samples), 1)),
        "median_ms": _available(percentile(0.5)),
        "p95_ms": _available(percentile(0.95)),
    }


def daily_series(records: list[dict], *, is_no_result: Callable[[dict], bool] | None = None) -> list[dict]:
    """Per-local-day activity. Bucketed by Europe/Bratislava calendar day
    (`analytics_time.local_date`), NOT by `ts // 86400` - a UTC bucket
    files everything an operator did between midnight and 02:00 CEST
    under the previous day."""
    buckets: dict[str, dict] = defaultdict(lambda: {"questions": 0, "no_results": 0, "confirmed_customer": 0})
    for record in records:
        day = local_date(record.get("ts"))
        if not day:
            continue
        bucket = buckets[day]
        bucket["questions"] += 1
        if is_no_result is not None and is_no_result(record):
            bucket["no_results"] += 1
        if classify_record(record) in CONFIRMED_CUSTOMER_ORIGINS:
            bucket["confirmed_customer"] += 1
    return [{"date": day, **buckets[day]} for day in sorted(buckets)]


def comparison(current: dict, previous: dict | None, keys: Iterable[str]) -> dict:
    """Period-over-period deltas (Section 15).

    `None` for a key whose previous value is zero: a change "from 0 to 12"
    has no meaningful percentage, and rendering it as +1200 % or +inf
    would be an invented number. The absolute delta is always given."""
    if previous is None:
        return {"available": False, "reason": "no comparable preceding period"}
    deltas = {}
    for key in keys:
        now_value = current.get(key)
        then_value = previous.get(key)
        if not isinstance(now_value, (int, float)) or not isinstance(then_value, (int, float)):
            continue
        deltas[key] = {
            "current": now_value,
            "previous": then_value,
            "delta": round(now_value - then_value, 4),
            "delta_pct": round((now_value - then_value) / then_value, 4) if then_value else None,
        }
    return {"available": True, "metrics": deltas}


# --------------------------------------------------------------------------
# Section 16 - Customer Conversation Explorer
# --------------------------------------------------------------------------

def index_by_interaction(records: list[dict]) -> dict[str, dict]:
    """Index a stream by `interaction_id`, keeping the FIRST record per
    id (streams are append-only and a duplicate id would be a retry)."""
    index: dict[str, dict] = {}
    for record in records:
        key = record.get("interaction_id")
        if key and key not in index:
            index[str(key)] = record
    return index


def conversation_rows(
    questions: list[dict],
    audit_turns: list[dict],
    event_records: list[dict],
    *,
    is_no_result: Callable[[dict], bool],
) -> list[dict]:
    """One row per customer question, joined to the answer that question
    actually produced.

    The join is on `interaction_id`. When a question has no matching audit
    turn the row says `answer_availability: "not_recorded"` - it NEVER
    fabricates or reconstructs an answer. Section 11 is explicit: answers
    that were never recorded remain unavailable, and Section 16 requires
    that "unavailable historical answer" stay distinguishable from
    "unanswered question". Those are two different fields here
    (`answer_availability` vs `is_no_result`), never one conflated flag."""
    audit_index = index_by_interaction(audit_turns)
    feedback_by_interaction: dict[str, list[int]] = defaultdict(list)
    events_by_interaction: dict[str, Counter] = defaultdict(Counter)
    for event in event_records:
        key = event.get("interaction_id")
        if not key:
            continue
        canonical = events_model.canonical_event_name(event.get("event_type"))
        if canonical:
            events_by_interaction[str(key)][canonical] += 1
        if canonical == events_model.CUSTOMER_FEEDBACK and isinstance(event.get("rating"), int):
            feedback_by_interaction[str(key)].append(int(event["rating"]))

    rows: list[dict] = []
    for question in questions:
        interaction_id = str(question.get("interaction_id") or "")
        turn = audit_index.get(interaction_id) if interaction_id else None
        ratings = feedback_by_interaction.get(interaction_id, [])
        rows.append(
            {
                "ts": question.get("ts"),
                "ts_display": local_date(question.get("ts")),
                "interaction_id": interaction_id or None,
                "language": question.get("language"),
                "question": question.get("message"),
                "intent": question.get("intent"),
                "primary_intent": question.get("primary_intent"),
                "subject": question.get("subject"),
                "traffic_origin": classify_record(question),
                "recommended_product_count": question.get("matches_count"),
                "is_no_result": is_no_result(question),
                "no_result_reason": question.get("no_result_reason"),
                "app_version": question.get("app_version"),
                "catalog_version": question.get("catalog_version"),
                "analytics_schema_version": question.get("analytics_schema_version"),
                "answer_availability": "recorded" if turn else "not_recorded",
                "answer": (turn or {}).get("answer"),
                "workflow_id": (turn or {}).get("workflow_id"),
                "latency_ms": (turn or {}).get("latency_ms"),
                "status_code": (turn or {}).get("status_code"),
                "conversation_hash": (turn or {}).get("conversation_hash"),
                "products": ((turn or {}).get("product_groups") or {}).get("products") or [],
                "cross_sell": ((turn or {}).get("product_groups") or {}).get("cross_sell") or [],
                "commerce_events": dict(events_by_interaction.get(interaction_id, {})),
                "feedback_ratings": ratings,
            }
        )
    rows.sort(key=lambda r: int(r.get("ts") or 0), reverse=True)
    return rows


def paginate(rows: list[dict], *, offset: int, limit: int) -> dict:
    """Server-side pagination (Section 16 / 44). The baseline admin
    readers were `limit`-capped but offset-less, so page 2 of a
    conversation list simply did not exist."""
    safe_offset = max(0, int(offset or 0))
    safe_limit = max(1, min(int(limit or 50), 200))
    page = rows[safe_offset : safe_offset + safe_limit]
    return {
        "total": len(rows),
        "offset": safe_offset,
        "limit": safe_limit,
        "returned": len(page),
        "has_more": safe_offset + len(page) < len(rows),
        "rows": page,
    }


# --------------------------------------------------------------------------
# Section 18 / 19 - Commerce and behavioural intelligence
# --------------------------------------------------------------------------

def product_engagement(event_records: list[dict], *, limit: int = 25) -> list[dict]:
    """Per-SKU impressions / clicks / cart attempts / confirmations, with
    rates that always carry their denominator.

    `observed_click_rate` is deliberately NOT called CTR-the-ranking-score:
    `app/behavioral.py` computes a SMOOTHED probability for ranking, and
    the December audit showed an operator cannot tell the two apart when
    both are labelled "CTR" (Section 19)."""
    deduped, _ = events_model.deduplicate(event_records)
    per_sku: dict[str, Counter] = defaultdict(Counter)
    for event in deduped:
        canonical = events_model.canonical_event_name(event.get("event_type"))
        if not canonical:
            continue
        skus = [event.get("product_sku")] if event.get("product_sku") else []
        skus.extend(event.get("product_skus") or [])
        for sku in skus:
            if sku:
                per_sku[str(sku)][canonical] += 1

    rows = []
    for sku, counts in per_sku.items():
        impressions = counts[events_model.RECOMMENDATION_IMPRESSION]
        clicks = counts[events_model.PRODUCT_CLICKED]
        attempts = counts[events_model.ADD_TO_CART_ATTEMPT]
        confirmed = counts[events_model.ADD_TO_CART_CONFIRMED]
        rows.append(
            {
                "product_sku": sku,
                "impressions": impressions,
                "clicks": clicks,
                "cart_attempts": attempts,
                "cart_confirmed": confirmed,
                "observed_click_rate": _ratio(clicks, impressions),
                "observed_click_rate_denominator": impressions,
                "observed_cart_confirmation_rate": _ratio(confirmed, attempts),
                "observed_cart_confirmation_rate_denominator": attempts,
                "total_touches": sum(counts.values()),
            }
        )
    rows.sort(key=lambda r: (r["cart_confirmed"], r["clicks"], r["impressions"]), reverse=True)
    return rows[: max(1, min(limit, 200))]


def recommended_but_unengaged(
    engagement_rows: list[dict], *, min_impressions: int = 20
) -> list[dict]:
    """Products shown often but never clicked (Section 18).

    Gated on `min_impressions` because "0 clicks on 3 impressions" is
    noise, not a signal - Section 41's minimum-sample-size rule applied to
    a merchandising report rather than to an alert."""
    return [
        row
        for row in engagement_rows
        if row["impressions"] >= min_impressions and row["clicks"] == 0
    ]


# --------------------------------------------------------------------------
# Section 38 - Multilingual intelligence
# --------------------------------------------------------------------------

SUPPORTED_LANGUAGES: tuple[str, ...] = ("sk", "cz", "de", "en", "pl", "hu", "vi")


def language_breakdown(questions: list[dict], *, is_no_result: Callable[[dict], bool]) -> list[dict]:
    """Per-language analytics for the seven Foodland storefronts.

    Every supported language is listed even at zero volume: a language
    missing from the table looks like a dashboard bug, while a language
    present with zero questions is the actual finding (Section 41's
    "missing language coverage" alert reads this).

    `unknown` collects records written before V2.31a, which carry no
    language field at all - shown separately rather than folded into
    Slovak."""
    by_language: dict[str, list[dict]] = defaultdict(list)
    for question in questions:
        language = str(question.get("language") or "").lower() or "unknown"
        by_language[language].append(question)

    rows = []
    for language in SUPPORTED_LANGUAGES + ("unknown",):
        records = by_language.get(language, [])
        no_results = [r for r in records if is_no_result(r)]
        rows.append(
            {
                "language": language,
                "questions": len(records),
                "sessions": len({r.get("session_id") for r in records if r.get("session_id")}),
                "no_results": len(no_results),
                "no_result_rate": _ratio(len(no_results), len(records)),
                "no_result_rate_denominator": len(records),
                "confirmed_customer_questions": len(filter_by_origins(records, CONFIRMED_CUSTOMER_ORIGINS)),
                "top_intents": [
                    {"intent": intent, "count": count}
                    for intent, count in Counter(
                        str(r.get("intent") or "unknown") for r in records
                    ).most_common(5)
                ],
                "instrumented": language != "unknown",
            }
        )
    # Any language seen in the data but outside the supported seven is a
    # real observation and must not be dropped.
    for language, records in sorted(by_language.items()):
        if language in SUPPORTED_LANGUAGES or language == "unknown":
            continue
        rows.append(
            {
                "language": language,
                "questions": len(records),
                "sessions": len({r.get("session_id") for r in records if r.get("session_id")}),
                "no_results": len([r for r in records if is_no_result(r)]),
                "no_result_rate": _ratio(len([r for r in records if is_no_result(r)]), len(records)),
                "no_result_rate_denominator": len(records),
                "confirmed_customer_questions": len(filter_by_origins(records, CONFIRMED_CUSTOMER_ORIGINS)),
                "top_intents": [],
                "instrumented": True,
                "unsupported_language": True,
            }
        )
    return rows


# --------------------------------------------------------------------------
# Section 34/35 - Product demand classification
# --------------------------------------------------------------------------

DEMAND_EXACT_PRODUCT_NOT_FOUND = "EXACT_PRODUCT_NOT_FOUND"
DEMAND_PRODUCT_EXISTS_SEARCH_FAILED = "PRODUCT_EXISTS_SEARCH_FAILED"
DEMAND_PRODUCT_OUT_OF_STOCK = "PRODUCT_OUT_OF_STOCK"
DEMAND_PRODUCT_HIDDEN = "PRODUCT_HIDDEN"
DEMAND_CATEGORY_MISMATCH = "CATEGORY_MISMATCH"
DEMAND_SYNONYM_MISSING = "SYNONYM_MISSING"
DEMAND_AMBIGUOUS_QUERY = "AMBIGUOUS_QUERY"
DEMAND_UNSUPPORTED_DIETARY_REQUIREMENT = "UNSUPPORTED_DIETARY_REQUIREMENT"
DEMAND_UNKNOWN_REASON = "UNKNOWN_REASON"

DEMAND_CLASSIFICATIONS: tuple[str, ...] = (
    DEMAND_EXACT_PRODUCT_NOT_FOUND,
    DEMAND_PRODUCT_EXISTS_SEARCH_FAILED,
    DEMAND_PRODUCT_OUT_OF_STOCK,
    DEMAND_PRODUCT_HIDDEN,
    DEMAND_CATEGORY_MISMATCH,
    DEMAND_SYNONYM_MISSING,
    DEMAND_AMBIGUOUS_QUERY,
    DEMAND_UNSUPPORTED_DIETARY_REQUIREMENT,
    DEMAND_UNKNOWN_REASON,
)

_DIET_TERMS = (
    "bezlepkov", "gluten", "vegan", "vegetarian", "pescatarian", "pescatarián",
    "halal", "kosher", "bez laktoz", "laktoz", "bez cukru", "keto",
)

_TOKEN_RE = re.compile(r"[a-zA-Z0-9À-ɏ]+")


def classify_demand(
    question: str,
    *,
    catalog_lookup: Callable[[str], dict],
) -> dict:
    """Why did this question find nothing? (Section 34)

    `catalog_lookup(term) -> {"matches": int, "in_stock": int, "visible": int}`
    is injected so this stays a pure function over catalog EVIDENCE. The
    rule Section 34 states explicitly - "Never classify a product as
    genuinely missing solely because semantic search produced no results"
    - is enforced structurally here: EXACT_PRODUCT_NOT_FOUND is only ever
    returned when the catalog lookup itself reports zero matching
    products. If the catalog does contain matches, the failure is
    attributed to retrieval (PRODUCT_EXISTS_SEARCH_FAILED), stock, or
    visibility - never to the assortment.
    """
    text = (question or "").strip().lower()
    tokens = [t for t in _TOKEN_RE.findall(text) if len(t) >= 3]
    if not tokens:
        return {"classification": DEMAND_AMBIGUOUS_QUERY, "evidence": {"reason": "no searchable token"}}

    if any(term in text for term in _DIET_TERMS):
        dietary = True
    else:
        dietary = False

    evidence = catalog_lookup(text)
    matches = int(evidence.get("matches", 0) or 0)
    in_stock = int(evidence.get("in_stock", 0) or 0)
    visible = int(evidence.get("visible", 0) or 0)

    if matches == 0:
        classification = (
            DEMAND_UNSUPPORTED_DIETARY_REQUIREMENT if dietary else DEMAND_EXACT_PRODUCT_NOT_FOUND
        )
    elif visible == 0:
        classification = DEMAND_PRODUCT_HIDDEN
    elif in_stock == 0:
        classification = DEMAND_PRODUCT_OUT_OF_STOCK
    else:
        classification = DEMAND_PRODUCT_EXISTS_SEARCH_FAILED

    return {"classification": classification, "evidence": dict(evidence, dietary_term_present=dietary)}


def demand_rows(
    no_result_questions: list[dict],
    *,
    catalog_lookup: Callable[[str], dict],
    normalize_key: Callable[[str], str],
    limit: int = 50,
) -> list[dict]:
    """Repeated missing-product demand, classified against catalog
    evidence and ranked by how many DISTINCT customers asked - not by raw
    question count, so one customer retrying a typo five times does not
    outrank five customers asking for the same genuinely absent
    product."""
    grouped: dict[str, dict] = {}
    for question in no_result_questions:
        message = str(question.get("message") or "").strip()
        key = normalize_key(message)
        if not key:
            continue
        bucket = grouped.setdefault(
            key,
            {
                "normalized": key,
                "example_question": message[:240],
                "question_count": 0,
                "client_hashes": set(),
                "languages": set(),
                "last_seen": 0,
                "intents": Counter(),
            },
        )
        bucket["question_count"] += 1
        if question.get("client_hash"):
            bucket["client_hashes"].add(question["client_hash"])
        if question.get("language"):
            bucket["languages"].add(str(question["language"]))
        bucket["last_seen"] = max(bucket["last_seen"], int(question.get("ts") or 0))
        bucket["intents"][str(question.get("intent") or "unknown")] += 1

    rows = []
    for bucket in grouped.values():
        verdict = classify_demand(bucket["example_question"], catalog_lookup=catalog_lookup)
        rows.append(
            {
                "normalized": bucket["normalized"],
                "example_question": bucket["example_question"],
                "question_count": bucket["question_count"],
                "distinct_clients": len(bucket["client_hashes"]),
                "languages": sorted(bucket["languages"]),
                "last_seen": bucket["last_seen"],
                "last_seen_display": local_date(bucket["last_seen"]),
                "intents": dict(bucket["intents"]),
                "classification": verdict["classification"],
                "catalog_evidence": verdict["evidence"],
            }
        )
    rows.sort(key=lambda r: (r["distinct_clients"], r["question_count"]), reverse=True)
    return rows[: max(1, min(limit, 200))]


# --------------------------------------------------------------------------
# Shared envelope
# --------------------------------------------------------------------------

def envelope(
    window: ReportingWindow,
    *,
    questions: list[dict],
    truncated: bool = False,
    extra: dict | None = None,
) -> dict:
    """The header every Control Center response carries.

    `window` so a payload always states the exact interval it describes
    (ROOT-01/ROOT-02), and `provenance` so the UI can tell the operator
    when a customer-only figure is a lower bound rather than a
    measurement (ROOT-04)."""
    previous = previous_window(window)
    payload = {
        "window": window.as_dict(),
        "previous_window": previous.as_dict() if previous else None,
        "provenance": provenance_summary(questions),
        "traffic_origins": list(TRAFFIC_ORIGINS),
        "truncated": truncated,
    }
    if extra:
        payload.update(extra)
    return payload
