"""
app/analytics_events.py  -  V2.31a Section 10: one canonical event
vocabulary, with idempotency, over the event streams that already exist.

WHY THIS EXISTS (docs/v2_31/V2_31_BASELINE_AUDIT.md, ROOT-06). Two gaps
were measured at baseline:

  1. `log_event()` appends unconditionally. `event_id` has been accepted
     from the widget and stored since V2.15d but is never used for
     anything, so a retried or double-fired event inflates impressions,
     clicks and cart counts with no way to tell.
  2. The live stream speaks `impression`/`click`/`search_submit`/
     `feedback`, while Section 10 names a twelve-event canonical model.
     Nothing mapped between them.

WHAT THIS IS NOT. It is NOT a second event system. Section 10 says
"Integrate existing event names through backward-compatible mappings.
Avoid duplicate event systems." - so this module is a *reporting*
vocabulary over `events.jsonl` exactly as `app/traffic_origin.py` is a
reporting vocabulary over `ExecutionContext`. `EventRequest.event_type`
is unchanged, `app/widget.js` is unchanged, and
`app/behavioral.py` / `app/fbt.py` / `app/learning_signals.py` keep
keying off the exact literal strings they always have (they match on
`"add_to_cart"` and friends; renaming those would be a silent behaviour
change to ranking, which V2.31 is explicitly not authorised to make).

IDEMPOTENCY. Deduplication happens primarily at READ time
(`deduplicate()`), not at write time. That is the direction that actually
holds: a write-time guard lives in process memory and is therefore empty
again after every Railway redeploy and absent entirely for the second
worker, so it can only ever be best-effort. Read-time dedup by
`event_id` is total - it holds across restarts, across workers, and
retroactively over records already on disk. `EventWriteGuard` below adds
the best-effort write-time half so the log also stays physically clean,
but no metric depends on it.

PURCHASES. The legacy `conversion` event is mapped to
`conversion_signal_unverified` and is deliberately NOT part of any
purchase metric. There is no order, payment or fulfilment integration
anywhere in this codebase (verified at baseline), so a completed purchase
cannot be observed and must never be inferred from a cart event
(Section 10, Section 48).
"""
from __future__ import annotations

from collections import Counter, OrderedDict

# --- Canonical vocabulary (Section 10) -------------------------------------

CONVERSATION_STARTED = "conversation_started"
QUESTION_SUBMITTED = "question_submitted"
ANSWER_GENERATED = "answer_generated"
ANSWER_DELIVERED = "answer_delivered"
PRODUCT_RECOMMENDED = "product_recommended"
RECOMMENDATION_IMPRESSION = "recommendation_impression"
PRODUCT_CLICKED = "product_clicked"
ADD_TO_CART_ATTEMPT = "add_to_cart_attempt"
ADD_TO_CART_CONFIRMED = "add_to_cart_confirmed"
ADD_TO_CART_FAILED = "add_to_cart_failed"
NO_RESULT = "no_result"
CUSTOMER_FEEDBACK = "customer_feedback"
CONVERSATION_CONTEXT_FAILURE = "conversation_context_failure"

#: Retained outside Section 10's twelve because they are real, useful
#: signals this product already emits and dropping them from the
#: vocabulary would make them unreportable.
AUTOCOMPLETE_SELECT = "autocomplete_select"
CONVERSION_SIGNAL_UNVERIFIED = "conversion_signal_unverified"

CANONICAL_EVENTS: tuple[str, ...] = (
    CONVERSATION_STARTED,
    QUESTION_SUBMITTED,
    ANSWER_GENERATED,
    ANSWER_DELIVERED,
    PRODUCT_RECOMMENDED,
    RECOMMENDATION_IMPRESSION,
    PRODUCT_CLICKED,
    ADD_TO_CART_ATTEMPT,
    ADD_TO_CART_CONFIRMED,
    ADD_TO_CART_FAILED,
    NO_RESULT,
    CUSTOMER_FEEDBACK,
    CONVERSATION_CONTEXT_FAILURE,
    AUTOCOMPLETE_SELECT,
    CONVERSION_SIGNAL_UNVERIFIED,
)

#: Legacy `EventRequest.event_type` -> canonical name.
#:
#: `add_to_cart` (the pre-V2.15d.2 literal, still emitted for backward
#: compatibility) maps to ADD_TO_CART_ATTEMPT rather than
#: ADD_TO_CART_CONFIRMED on purpose: every confirmed add is also an
#: attempt, so counting a legacy record as an attempt is a true statement
#: and a lower bound, whereas counting it as a confirmation would
#: manufacture confirmations that were never observed. `legacy_event` on
#: the normalised record flags it so a report can say how much of an
#: attempt count came from the ambiguous legacy literal.
LEGACY_EVENT_MAP: dict[str, str] = {
    "impression": RECOMMENDATION_IMPRESSION,
    "click": PRODUCT_CLICKED,
    "add_to_cart": ADD_TO_CART_ATTEMPT,
    "add_to_cart_attempt": ADD_TO_CART_ATTEMPT,
    "add_to_cart_confirmed": ADD_TO_CART_CONFIRMED,
    "add_to_cart_failed": ADD_TO_CART_FAILED,
    "no_result": NO_RESULT,
    "autocomplete_select": AUTOCOMPLETE_SELECT,
    "search_submit": QUESTION_SUBMITTED,
    "feedback": CUSTOMER_FEEDBACK,
    "conversion": CONVERSION_SIGNAL_UNVERIFIED,
}

#: Event names whose only source today is the legacy literal `add_to_cart`
#: (i.e. may be inflated by the ambiguity documented above).
AMBIGUOUS_LEGACY_SOURCES: frozenset[str] = frozenset({"add_to_cart"})

#: Canonical events for which NO source exists in this build. Reported as
#: `unavailable`, never as zero - a zero reads as "measured and none
#: happened", which would be a lie (Section 15: "Missing metrics must
#: appear as unavailable, not as zero").
UNINSTRUMENTED_EVENTS: frozenset[str] = frozenset(
    {
        # Derivable only once a conversation-level event is emitted; today
        # conversations are inferred from session_id grouping instead.
        CONVERSATION_STARTED,
        # Server-side answer lifecycle. `customer_audit.jsonl` records the
        # delivered answer, but not as a discrete event with its own id.
        ANSWER_GENERATED,
        ANSWER_DELIVERED,
        # The backend knows what it recommended (recommendation_decisions
        # .jsonl), but does not emit a per-product event for it.
        PRODUCT_RECOMMENDED,
        # No instrumentation exists for a context-preservation failure.
        CONVERSATION_CONTEXT_FAILURE,
    }
)


def canonical_event_name(raw: str | None) -> str | None:
    """Legacy or canonical name in, canonical name out. Unknown names
    return None rather than being coerced into a neighbouring bucket -
    an unmapped event must show up as unmapped, not as a click."""
    if not raw:
        return None
    name = str(raw).strip()
    if name in CANONICAL_EVENTS:
        return name
    return LEGACY_EVENT_MAP.get(name)


def normalize_record(record: dict) -> dict:
    """A shallow, additive view of a stored event: the original record
    plus `canonical_event_type` and `legacy_event`. The input dict is
    never mutated - readers downstream still see the raw record exactly as
    persisted."""
    raw = record.get("event_type")
    normalized = dict(record)
    normalized["canonical_event_type"] = canonical_event_name(raw)
    normalized["legacy_event"] = str(raw or "") in AMBIGUOUS_LEGACY_SOURCES
    return normalized


def deduplicate(records: list[dict]) -> tuple[list[dict], int]:
    """Drop repeated deliveries of the SAME event.

    Identity is `event_id` when the record has one. A record WITHOUT an
    `event_id` is never deduplicated - it is kept as-is, because two
    genuinely separate impressions of the same product in the same session
    are indistinguishable without one, and silently collapsing them would
    under-count real behaviour. (Every `app/widget.js` click /
    add_to_cart* / impression / no_result event has carried an
    `event_id` since V2.15d.2; records without one are overwhelmingly
    pre-V2.15d history.)

    Returns `(kept, duplicates_removed)` so a caller can SHOW the
    duplicate count rather than quietly improving its own numbers.
    First occurrence in input order wins; callers that care about
    chronology sort before calling."""
    seen: set[str] = set()
    kept: list[dict] = []
    removed = 0
    for record in records:
        event_id = record.get("event_id")
        if event_id:
            key = str(event_id)
            if key in seen:
                removed += 1
                continue
            seen.add(key)
        kept.append(record)
    return kept, removed


class EventWriteGuard:
    """Best-effort, in-process suppression of an event_id this worker has
    already written.

    Bounded LRU so a long-lived process cannot grow it without limit.
    Explicitly best-effort: it is empty after a restart and is not shared
    between workers, which is exactly why `deduplicate()` above - not this
    - is what any metric relies on."""

    def __init__(self, capacity: int = 20000) -> None:
        self._capacity = max(1, int(capacity))
        self._seen: OrderedDict[str, None] = OrderedDict()

    def seen_before(self, event_id: str | None) -> bool:
        """True when this exact event_id was already accepted by THIS
        process. Always False for an empty id - an event with no id cannot
        be recognised as a repeat."""
        if not event_id:
            return False
        key = str(event_id)
        if key in self._seen:
            self._seen.move_to_end(key)
            return True
        self._seen[key] = None
        if len(self._seen) > self._capacity:
            self._seen.popitem(last=False)
        return False

    def reset(self) -> None:
        self._seen.clear()


def event_counts(records: list[dict]) -> dict[str, int]:
    """Counts keyed by CANONICAL name, with every canonical event present
    and uninstrumented ones omitted (the caller reports those as
    unavailable). Unmapped raw names are collected under
    `_unmapped` so they are visible instead of lost."""
    counts: Counter[str] = Counter()
    for record in records:
        name = canonical_event_name(record.get("event_type"))
        counts[name or "_unmapped"] += 1
    result = {name: counts.get(name, 0) for name in CANONICAL_EVENTS if name not in UNINSTRUMENTED_EVENTS}
    if counts.get("_unmapped"):
        result["_unmapped"] = counts["_unmapped"]
    return result


def commerce_funnel(records: list[dict]) -> dict:
    """The commerce funnel with honest denominators (Section 18 / 48).

    Every rate here states the denominator it used. Rates are None - not
    0.0 - when the denominator is zero, because "0 % click-through on 0
    impressions" is not a measurement. `verified_purchases` is always
    `None` with `purchase_integration: False`: no order, payment or
    fulfilment integration exists in this codebase, so a purchase cannot
    be observed (and `conversion_signal_unverified` is NOT one)."""
    deduped, duplicates_removed = deduplicate(records)
    counts = event_counts(deduped)

    impressions = counts.get(RECOMMENDATION_IMPRESSION, 0)
    clicks = counts.get(PRODUCT_CLICKED, 0)
    attempts = counts.get(ADD_TO_CART_ATTEMPT, 0)
    confirmed = counts.get(ADD_TO_CART_CONFIRMED, 0)
    failed = counts.get(ADD_TO_CART_FAILED, 0)
    legacy_attempts = sum(1 for r in deduped if str(r.get("event_type") or "") in AMBIGUOUS_LEGACY_SOURCES)

    def ratio(numerator: int, denominator: int) -> float | None:
        return (numerator / denominator) if denominator else None

    return {
        "events_considered": len(records),
        "duplicates_removed": duplicates_removed,
        "counts": counts,
        "uninstrumented_events": sorted(UNINSTRUMENTED_EVENTS),
        "click_through_rate": ratio(clicks, impressions),
        "click_through_rate_denominator": impressions,
        "cart_attempt_rate_per_click": ratio(attempts, clicks),
        "cart_attempt_rate_denominator": clicks,
        "cart_confirmation_rate": ratio(confirmed, attempts),
        "cart_confirmation_rate_denominator": attempts,
        "add_to_cart_failed": failed,
        "legacy_ambiguous_attempt_events": legacy_attempts,
        "verified_purchases": None,
        "purchase_integration_available": False,
        "revenue": None,
    }
