"""
app/analytics_time.py  -  V2.31a: one definition of "what time is it" for
every analytics reader, writer and export in this codebase.

WHY THIS EXISTS (docs/v2_31/V2_31_BASELINE_AUDIT.md, ROOT-03). Before this
module the entire analytics stack had exactly one notion of time: a bare
Unix `ts` integer written by log_question()/log_event()/customer_audit, and
exactly one place that ever converted it for a human: the dashboard's
`new Date(ts * 1000).toLocaleString("sk-SK")`. There was no timezone
handling on the server at all. That is why "last 7 days" could never line
up with a calendar boundary and why two requests seconds apart covered
different spans.

THE CONTRACT:
  - Storage and comparison are ALWAYS UTC epoch seconds. Nothing in this
    module changes how a single byte is persisted - every existing record
    stays exactly as readable as it was.
  - PRESENTATION and CALENDAR BOUNDARIES are always Europe/Bratislava,
    the administrator display timezone named in the V2.31 brief.

TIMEZONE SOURCE. `zoneinfo.ZoneInfo("Europe/Bratislava")` is used whenever
the host provides an IANA tz database (every Linux container, including
Railway). Windows ships no tz database and CPython has no bundled copy, so
a bare `ZoneInfo(...)` raises `ZoneInfoNotFoundError` on a developer
machine - which would make every analytics test environment-dependent. The
fallback below implements the EU directive Slovakia has followed without
change since 1996 (CET = UTC+1; CEST = UTC+2 from 01:00 UTC on the last
Sunday of March to 01:00 UTC on the last Sunday of October). It is used
ONLY when no tz database is installed, and `timezone_source()` reports
which of the two is active so an operator can see it rather than guess.
Deliberately NOT solved by adding a `tzdata` dependency: a 13-line, fully
tested rule for one fixed zone is a smaller and more auditable surface
than a new runtime package, and the real tz database still wins wherever
it exists.
"""
from __future__ import annotations

import datetime as _dt
import time
from functools import lru_cache

DISPLAY_TIMEZONE = "Europe/Bratislava"

_CET = _dt.timedelta(hours=1)
_CEST = _dt.timedelta(hours=2)


def _last_sunday(year: int, month: int) -> _dt.date:
    """The last Sunday of `month` in `year` - the day both EU DST
    transitions always fall on."""
    if month == 12:
        next_month_first = _dt.date(year + 1, 1, 1)
    else:
        next_month_first = _dt.date(year, month + 1, 1)
    last_day = next_month_first - _dt.timedelta(days=1)
    # weekday(): Monday==0 ... Sunday==6
    return last_day - _dt.timedelta(days=(last_day.weekday() + 1) % 7)


class _EuropeBratislavaFallback(_dt.tzinfo):
    """CET/CEST per the EU rule, used only when no IANA tz database is
    installed on the host.

    Implemented with the standard `tzinfo` convention CPython's own
    documentation example uses: `utcoffset()`/`dst()` receive a datetime
    whose FIELDS are local time, so the transition instants are expressed
    in local terms (02:00 local standard on the last Sunday of March,
    03:00 local daylight on the last Sunday of October - the local
    rendering of the directive's 01:00 UTC). Following that convention is
    what lets the inherited `tzinfo.fromutc()` stay correct, and avoids
    the infinite recursion an implementation that calls `astimezone()`
    from inside `utcoffset()` would hit."""

    def tzname(self, dt: _dt.datetime | None) -> str:
        return "CEST" if self.dst(dt) else "CET"

    def utcoffset(self, dt: _dt.datetime | None) -> _dt.timedelta:
        return _CET + self.dst(dt)

    def dst(self, dt: _dt.datetime | None) -> _dt.timedelta:
        if dt is None:
            return _dt.timedelta(0)
        naive_local = dt.replace(tzinfo=None)
        year = naive_local.year
        start = _dt.datetime.combine(_last_sunday(year, 3), _dt.time(2, 0))
        end = _dt.datetime.combine(_last_sunday(year, 10), _dt.time(3, 0))
        return (_CEST - _CET) if start <= naive_local < end else _dt.timedelta(0)


@lru_cache(maxsize=1)
def _resolved_timezone() -> tuple[_dt.tzinfo, str]:
    try:
        from zoneinfo import ZoneInfo

        return ZoneInfo(DISPLAY_TIMEZONE), "zoneinfo"
    except Exception:
        return _EuropeBratislavaFallback(), "builtin_eu_rule"


def display_timezone() -> _dt.tzinfo:
    """The administrator display timezone (Europe/Bratislava)."""
    return _resolved_timezone()[0]


def timezone_source() -> str:
    """`"zoneinfo"` when the host's IANA tz database is in use,
    `"builtin_eu_rule"` when the documented fallback above is. Surfaced in
    /health and in the Control Center's System Health section so this is
    never a silent assumption."""
    return _resolved_timezone()[1]


def now_ts() -> int:
    """Current time as UTC epoch seconds - the single unit every analytics
    record is stored and compared in."""
    return int(time.time())


def to_display(ts: float | None) -> _dt.datetime | None:
    """UTC epoch seconds -> an aware datetime in the administrator display
    timezone. None in, None out (a missing timestamp must stay missing,
    never become the epoch)."""
    if ts is None:
        return None
    return _dt.datetime.fromtimestamp(int(ts), tz=_dt.UTC).astimezone(display_timezone())


def format_display(ts: float | None) -> str | None:
    """ISO-8601 with the real local offset, e.g.
    `2026-12-19T22:37:04+01:00`. Chosen over a localized human string so
    exports stay machine-parseable and unambiguous."""
    moment = to_display(ts)
    return None if moment is None else moment.isoformat(timespec="seconds")


def local_date(ts: float | None) -> str | None:
    """The calendar date a timestamp belongs to IN THE DISPLAY TIMEZONE -
    the correct bucket key for any "daily activity" series. Bucketing by
    `ts // 86400` instead (the obvious shortcut) silently buckets by UTC
    day, which in CEST puts everything a Bratislava operator did between
    00:00 and 02:00 into the previous day."""
    moment = to_display(ts)
    return None if moment is None else moment.date().isoformat()


def start_of_local_day(ts: float | None = None) -> int:
    """UTC epoch seconds of 00:00:00 local on the day `ts` falls in."""
    moment = to_display(now_ts() if ts is None else ts)
    assert moment is not None  # to_display only returns None for a None input
    midnight = _dt.datetime.combine(moment.date(), _dt.time(0, 0), tzinfo=moment.tzinfo)
    return int(midnight.timestamp())


def shift_local_days(ts: int, days: int) -> int:
    """Move a timestamp by whole LOCAL calendar days, preserving 00:00
    local across a DST transition. Plain epoch arithmetic
    (`ts - days * 86400`) is wrong twice a year: it lands on 23:00 or
    01:00 local instead of midnight, so a "30 day" window silently becomes
    29 days 23 hours or 30 days 1 hour and stops reconciling with the
    daily series."""
    moment = to_display(ts)
    assert moment is not None
    shifted = _dt.datetime.combine(
        moment.date() + _dt.timedelta(days=days),
        moment.time(),
        tzinfo=display_timezone(),
    )
    return int(shifted.timestamp())
