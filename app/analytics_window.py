"""
app/analytics_window.py  -  V2.31a: ONE reporting-period definition shared
by every analytics endpoint, every dashboard section and every export.

WHY THIS EXISTS (docs/v2_31/V2_31_BASELINE_AUDIT.md, ROOT-02 / ROOT-03).
Before this module, "the reporting period" was an `int days` query
parameter that each endpoint defaulted differently (summary=7,
events-summary=30, events-detail=1) and that
`app.main.read_jsonl_events()` then collapsed into
`max(1, min(int(days or 7), 90))` plus a rolling `now - days*86400`
subtraction. Three consequences, all observed:

  1. "All available history" was inexpressible - anything over 90 days was
     silently clamped, and `days=0` silently became 7.
  2. Windows were rolling from the instant of the request, so two calls
     seconds apart covered different spans and no window ever aligned
     with a calendar boundary in any timezone.
  3. Two sections of the same dashboard, on the same screen, could
     legitimately be showing different periods.

WHAT A WINDOW IS. A half-open interval `[start_ts, end_ts)` in UTC epoch
seconds, plus the metadata needed to explain itself to an operator. Every
reader filters with `window.contains(ts)`; nothing re-derives bounds.

CALENDAR vs ROLLING - a deliberate, visible split:
  - Multi-day periods (7d/14d/30d/60d/90d and custom ranges) are
    CALENDAR-ALIGNED to Europe/Bratislava midnights and end at the start
    of tomorrow local. Both bounds are therefore stable for the whole
    local day, which is what makes "identical filters return reproducible
    results" (Section 48) actually true rather than approximately true.
  - `24h` is genuinely a ROLLING trailing 24 hours, because that is what
    an operator watching an incident means by it. It is quantized to the
    start of the current minute and reports `boundary="rolling"` so the
    dashboard can label it as such instead of implying reproducibility it
    does not have.
  - `all` is UNBOUNDED below (`start_ts is None`). It is the only way to
    express "all available history", and it never clamps.

BACKWARD COMPATIBILITY. `resolve(days=N)` still accepts every value the
old endpoints accepted and produces the equivalent window, so an existing
caller or bookmarked URL keeps working. The 90-day clamp is gone, but a
`days` value is still bounded (see `_MAX_DAYS`) so a hostile caller cannot
ask for an unbounded scan by accident - `period="all"` is the explicit,
auditable way to do that.
"""
from __future__ import annotations

import datetime as _dt
from dataclasses import dataclass

from app.analytics_time import (
    DISPLAY_TIMEZONE,
    display_timezone,
    format_display,
    now_ts,
    shift_local_days,
    start_of_local_day,
)

# Canonical period keys. These are the ONLY values the API accepts for
# `period`; anything else is rejected rather than silently coerced, so a
# typo surfaces as an error instead of as quietly wrong numbers.
PERIOD_24H = "24h"
PERIOD_7D = "7d"
PERIOD_14D = "14d"
PERIOD_30D = "30d"
PERIOD_60D = "60d"
PERIOD_90D = "90d"
PERIOD_ALL = "all"
PERIOD_CUSTOM = "custom"

PERIOD_KEYS: tuple[str, ...] = (
    PERIOD_24H,
    PERIOD_7D,
    PERIOD_14D,
    PERIOD_30D,
    PERIOD_60D,
    PERIOD_90D,
    PERIOD_ALL,
    PERIOD_CUSTOM,
)

_CALENDAR_DAYS: dict[str, int] = {
    PERIOD_7D: 7,
    PERIOD_14D: 14,
    PERIOD_30D: 30,
    PERIOD_60D: 60,
    PERIOD_90D: 90,
}

_LABELS: dict[str, str] = {
    PERIOD_24H: "Last 24 hours",
    PERIOD_7D: "Last 7 days",
    PERIOD_14D: "Last 14 days",
    PERIOD_30D: "Last 30 days",
    PERIOD_60D: "Last 60 days",
    PERIOD_90D: "Last 90 days",
    PERIOD_ALL: "All available history",
    PERIOD_CUSTOM: "Custom range",
}

BOUNDARY_CALENDAR = "calendar"
BOUNDARY_ROLLING = "rolling"
BOUNDARY_UNBOUNDED = "unbounded"

# A `days=` value is still bounded so an accidental `days=100000` cannot
# turn into an unbounded scan; `period="all"` is the explicit way to ask
# for everything. 3650 ~= 10 years, far beyond any retention this project
# configures.
_MAX_DAYS = 3650

DEFAULT_PERIOD = PERIOD_30D


class ReportingWindowError(ValueError):
    """Raised for a period/range the caller cannot have meant. Callers in
    app.main translate this into HTTP 400 - never into a silent default,
    which is exactly the behaviour ROOT-03 is about."""


@dataclass(frozen=True)
class ReportingWindow:
    """A half-open `[start_ts, end_ts)` UTC window plus everything an
    operator needs to see to trust it."""

    period: str
    label: str
    start_ts: int | None
    end_ts: int
    boundary: str
    days: int | None
    timezone: str = DISPLAY_TIMEZONE

    def contains(self, ts: float | None) -> bool:
        """The ONLY membership test any analytics reader should use."""
        if ts is None:
            return False
        try:
            moment = int(ts)
        except (TypeError, ValueError):
            return False
        if moment >= self.end_ts:
            return False
        return self.start_ts is None or moment >= self.start_ts

    @property
    def is_unbounded(self) -> bool:
        return self.start_ts is None

    def as_dict(self) -> dict:
        """Serialized form returned alongside EVERY analytics payload, so
        a response always states the exact window it was computed over
        rather than leaving the reader to assume it matched the filter
        they think they set."""
        return {
            "period": self.period,
            "label": self.label,
            "start_ts": self.start_ts,
            "end_ts": self.end_ts,
            "start_display": format_display(self.start_ts),
            "end_display": format_display(self.end_ts),
            "boundary": self.boundary,
            "days": self.days,
            "timezone": self.timezone,
        }


def _parse_date(value: str, *, field: str) -> _dt.date:
    try:
        return _dt.date.fromisoformat(value.strip())
    except Exception as exc:
        raise ReportingWindowError(
            f"{field} must be an ISO date (YYYY-MM-DD), got {value!r}"
        ) from exc


def _local_midnight(day: _dt.date) -> int:
    return int(_dt.datetime.combine(day, _dt.time(0, 0), tzinfo=display_timezone()).timestamp())


def resolve(
    period: str | None = None,
    *,
    days: int | None = None,
    start: str | None = None,
    end: str | None = None,
    now: int | None = None,
) -> ReportingWindow:
    """Resolve the one window this request is about.

    Precedence is explicit and never falls back silently:
      1. `period="custom"` (or any `start`/`end` given) -> a calendar
         custom range; `start`/`end` are inclusive local calendar dates.
      2. an explicit `period` from PERIOD_KEYS.
      3. a legacy `days=N` integer (backward compatibility).
      4. DEFAULT_PERIOD.
    """
    reference = now_ts() if now is None else int(now)

    if (start or end) and period not in (None, PERIOD_CUSTOM):
        raise ReportingWindowError(
            f"period={period!r} cannot be combined with an explicit start/end range"
        )

    if period == PERIOD_CUSTOM or start or end:
        if not start or not end:
            raise ReportingWindowError("a custom range requires both start and end (YYYY-MM-DD)")
        start_date = _parse_date(start, field="start")
        end_date = _parse_date(end, field="end")
        if end_date < start_date:
            raise ReportingWindowError("end must not be earlier than start")
        start_ts = _local_midnight(start_date)
        # `end` is an INCLUSIVE calendar date for the operator, so the
        # half-open bound is the start of the following local day -
        # otherwise a single-day range would select nothing at all.
        end_ts = _local_midnight(end_date + _dt.timedelta(days=1))
        span_days = (end_date - start_date).days + 1
        return ReportingWindow(
            period=PERIOD_CUSTOM,
            label=f"{start_date.isoformat()} - {end_date.isoformat()}",
            start_ts=start_ts,
            end_ts=end_ts,
            boundary=BOUNDARY_CALENDAR,
            days=span_days,
        )

    if period is None and days is not None:
        try:
            requested = int(days)
        except (TypeError, ValueError) as exc:
            raise ReportingWindowError(f"days must be an integer, got {days!r}") from exc
        if requested <= 0:
            raise ReportingWindowError(
                "days must be positive; use period='all' for all available history"
            )
        requested = min(requested, _MAX_DAYS)
        # Map the five dashboard-native values onto their canonical period
        # key so a legacy `days=7` request and a `period=7d` request are
        # provably the SAME window, not two windows that merely agree.
        for key, span in _CALENDAR_DAYS.items():
            if span == requested:
                period = key
                break
        else:
            return _calendar_window(PERIOD_CUSTOM, requested, reference, label=f"Last {requested} days")

    if period is None:
        period = DEFAULT_PERIOD

    period = str(period).strip().lower()
    if period not in PERIOD_KEYS:
        raise ReportingWindowError(
            f"unknown period {period!r}; expected one of {', '.join(PERIOD_KEYS)}"
        )

    if period == PERIOD_ALL:
        return ReportingWindow(
            period=PERIOD_ALL,
            label=_LABELS[PERIOD_ALL],
            start_ts=None,
            # Still bounded above by "start of tomorrow local" so a record
            # with a corrupt far-future timestamp cannot appear in a
            # report as though it had already happened.
            end_ts=shift_local_days(start_of_local_day(reference), 1),
            boundary=BOUNDARY_UNBOUNDED,
            days=None,
        )

    if period == PERIOD_24H:
        end_ts = reference - (reference % 60)  # quantize to the minute
        return ReportingWindow(
            period=PERIOD_24H,
            label=_LABELS[PERIOD_24H],
            start_ts=end_ts - 86400,
            end_ts=end_ts,
            boundary=BOUNDARY_ROLLING,
            days=1,
        )

    return _calendar_window(period, _CALENDAR_DAYS[period], reference, label=_LABELS[period])


def _calendar_window(period: str, span_days: int, reference: int, *, label: str) -> ReportingWindow:
    today_start = start_of_local_day(reference)
    return ReportingWindow(
        period=period,
        label=label,
        # `span_days` counts today as one of them, so the first included
        # local day is (span_days - 1) days back - "last 7 days" means
        # today plus the six complete days before it, not today plus seven.
        start_ts=shift_local_days(today_start, -(span_days - 1)),
        end_ts=shift_local_days(today_start, 1),
        boundary=BOUNDARY_CALENDAR,
        days=span_days,
    )


def previous_window(window: ReportingWindow) -> ReportingWindow | None:
    """The equivalent period immediately before `window`, for the
    period-over-period comparison Section 15 requires.

    Returns None for an unbounded window: "the period before all available
    history" is not a thing, and inventing one would produce a comparison
    against a window that is guaranteed empty - which reads as a 100 %
    decline rather than as "not applicable"."""
    if window.start_ts is None:
        return None
    span = window.end_ts - window.start_ts
    return ReportingWindow(
        period=window.period,
        label=f"Previous {window.label.lower()}",
        start_ts=window.start_ts - span,
        end_ts=window.start_ts,
        boundary=window.boundary,
        days=window.days,
    )


def filter_records(records: list[dict], window: ReportingWindow, *, ts_field: str = "ts") -> list[dict]:
    """Apply a window to already-loaded records. One implementation, so a
    section can never disagree with an export about what "in period"
    means."""
    return [r for r in records if window.contains(r.get(ts_field))]
