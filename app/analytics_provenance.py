"""
app/analytics_provenance.py  -  V2.31a: the provenance block every
analytics record written during one request shares.

WHY A CONTEXT VARIABLE. `app.main.log_question()` is called from roughly
thirteen places across `app/main.py` and `app/workflow_executor.py`, one
per terminal branch of the routing cascade. ROOT-04 requires every one of
those records to carry traffic origin, language and release identity.
Threading five more positional arguments through thirteen call sites and
four handler signatures would be a large diff across the most
regression-sensitive code in the project, for data that is identical for
all of them within a single request.

A `contextvars.ContextVar` is the right shape for exactly that: one
value, set once per request, read wherever it is needed, and - unlike a
module global - correctly isolated per task and per thread. FastAPI's
sync endpoints run in a worker threadpool that propagates the calling
context, so a value set at the top of the request is visible to every
logger below it and to nothing above it.

ISOLATION IS THE WHOLE POINT. `bind()` returns a token and the caller
MUST reset it in a `finally` (see `app.main._chat_internal`). Without
that reset, a pooled worker thread would carry one customer's language
and origin into the next request on the same thread - the exact class of
cross-request contamination V2.9 session isolation exists to prevent.
`scope()` is the context-manager form and is what callers should use.

WHAT IT IS NOT. It carries no customer identity: no session id, no client
id, no message text, no answer text. Only the per-request facts that
describe *where a record came from*, never *who it came from*.
"""
from __future__ import annotations

import contextlib
from contextvars import ContextVar, Token
from dataclasses import dataclass, replace

from app.execution_context import ExecutionContext
from app.release_identity import ANALYTICS_SCHEMA_VERSION, APP_VERSION, git_commit
from app.traffic_origin import UNKNOWN_ORIGIN, classify


@dataclass(frozen=True)
class AnalyticsProvenance:
    """Immutable per-request provenance. Frozen so a downstream logger
    cannot mutate what a sibling logger will read."""

    traffic_origin: str = UNKNOWN_ORIGIN
    execution_mode: str | None = None
    language: str | None = None
    app_version: str = APP_VERSION
    git_commit: str | None = None
    catalog_version: str | None = None
    knowledge_version: str | None = None
    analytics_schema_version: int = ANALYTICS_SCHEMA_VERSION

    def as_record_fields(self) -> dict:
        """The exact keys appended to an analytics record. Every value is
        either a real observation or None - never a placeholder."""
        return {
            "traffic_origin": self.traffic_origin,
            "execution_context": self.execution_mode,
            "language": self.language,
            "app_version": self.app_version,
            "git_commit": self.git_commit,
            "catalog_version": self.catalog_version,
            "knowledge_version": self.knowledge_version,
            "analytics_schema_version": self.analytics_schema_version,
        }


#: Returned whenever nothing is bound, so a logger that runs outside any
#: request (a script, a direct unit-test call into a branch) still
#: produces a well-formed record that is HONESTLY marked as having no
#: established provenance.
UNBOUND = AnalyticsProvenance()

#: The default is deliberately `None`, not `UNBOUND`: the two states
#: "nothing is bound" and "a request bound an all-defaults block" must
#: stay distinguishable, otherwise `set_language()` cannot tell whether it
#: is refining a live request or writing into the process-wide default
#: (which would leak one caller's language to the next).
_current: ContextVar[AnalyticsProvenance | None] = ContextVar(
    "foodland_analytics_provenance", default=None
)


def current() -> AnalyticsProvenance:
    return _current.get() or UNBOUND


def bind(provenance: AnalyticsProvenance) -> Token:
    return _current.set(provenance)


def reset(token: Token) -> None:
    _current.reset(token)


@contextlib.contextmanager
def scope(provenance: AnalyticsProvenance):
    """Bind for the duration of a request and always unbind afterwards.

    The `finally` is load-bearing, not defensive: these run on pooled
    worker threads."""
    token = bind(provenance)
    try:
        yield provenance
    finally:
        reset(token)


def set_language(language: str | None) -> None:
    """Refine the bound provenance once the request has actually detected
    the customer's language.

    Separate from `bind()` because language is derived part-way through
    `_chat_impl()` (by `detect_query_language()`), while origin and
    release identity are known before the pipeline starts. Re-deriving the
    language here instead would mean calling the detector twice per
    request and risking the two answers disagreeing.

    A no-op when nothing is bound, so a direct call from a script or test
    cannot leak a language into the process-wide default."""
    if not language:
        return
    existing = _current.get()
    if existing is None:
        return
    _current.set(replace(existing, language=str(language)))


def for_request(
    execution_context: ExecutionContext | None,
    *,
    admin_scope: str | None = None,
    declared_origin: str | None = None,
    catalog_version: str | None = None,
    knowledge_version: str | None = None,
    language: str | None = None,
) -> AnalyticsProvenance:
    """Build the provenance block for one request from server-side facts
    only. See `app.traffic_origin.classify()` for the trust model."""
    return AnalyticsProvenance(
        traffic_origin=classify(
            execution_context, admin_scope=admin_scope, declared_origin=declared_origin
        ),
        execution_mode=execution_context.mode.value if execution_context is not None else None,
        language=language,
        app_version=APP_VERSION,
        git_commit=git_commit(),
        catalog_version=catalog_version,
        knowledge_version=knowledge_version,
        analytics_schema_version=ANALYTICS_SCHEMA_VERSION,
    )
