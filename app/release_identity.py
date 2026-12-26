"""
app/release_identity.py  -  V2.31a/h Section 40: who, exactly, answered
this question.

WHY THIS EXISTS (docs/v2_31/V2_31_BASELINE_AUDIT.md, BASELINE-01). At
audit time `/health` exposed no application version, no commit, no catalog
snapshot identity and no analytics schema version, and
`FastAPI(..., version="0.1.0")` was a literal that had never been bumped.
It was therefore impossible, by ANY read-only mechanism, to establish
which code revision was serving production - which in turn makes every
"did the release help?" question unanswerable, and is why the V2.31
baseline audit refuses to state a deployed version at all.

Every identity here is either read from the environment the platform
itself sets, or derived from data already loaded in-process. Nothing is
invented: a value that cannot be established is reported as `None`, never
as a plausible-looking placeholder. An operator must be able to tell
"unknown" apart from "known to be X".

COST. `git_commit()` and `analytics_schema_version()` are pure env/constant
lookups. `catalog_snapshot()` hashes the in-memory product id list, which
is O(products) - so it is cached per (count, first id, last id) and
recomputed only when the feed actually changes. Nothing in this module is
called from a customer-facing request path.
"""
from __future__ import annotations

import hashlib
import os
import subprocess
from functools import lru_cache
from pathlib import Path

#: The Foodland AI Seller application version. Bumped by hand as part of a
#: release, which is the point: it is a statement about what this code IS,
#: not a build number that drifts on its own.
APP_VERSION = "2.32.0"

#: Schema version for the analytics records this build writes. Bumped
#: whenever a record gains or changes a field, so a reader can tell a
#: V2.31 record (provenance, language, latency, answer status) apart from
#: a pre-V2.31 record that is missing all of them - without guessing from
#: which keys happen to be present.
ANALYTICS_SCHEMA_VERSION = 2

#: Pre-V2.31 records carry no schema version at all. Readers normalise a
#: missing value to this so comparisons stay total.
LEGACY_ANALYTICS_SCHEMA_VERSION = 1

_GIT_COMMIT_ENV_VARS = (
    # Railway sets this automatically on every deployment built from a
    # connected repository - so a Railway deploy gets a real commit id
    # with no extra configuration whatsoever.
    "RAILWAY_GIT_COMMIT_SHA",
    # Generic escape hatches for any other host / container build.
    "GIT_COMMIT_SHA",
    "SOURCE_COMMIT",
    "GIT_COMMIT",
)


@lru_cache(maxsize=1)
def git_commit() -> str | None:
    """Full commit sha of the running code, or None when it genuinely
    cannot be established.

    Order: platform environment variable > `git rev-parse HEAD` in the
    repository directory (works for a local developer run) > None. The
    `git` call is wrapped tightly and never raises: a production container
    built from a tarball has no `.git` directory, and that must report
    `None` rather than crash startup."""
    for var in _GIT_COMMIT_ENV_VARS:
        value = os.getenv(var, "").strip()
        if value:
            return value
    try:
        root = Path(__file__).resolve().parents[1]
        if not (root / ".git").exists():
            return None
        out = subprocess.check_output(
            ["git", "rev-parse", "HEAD"],
            cwd=str(root),
            text=True,
            stderr=subprocess.DEVNULL,
            timeout=5,
        ).strip()
        return out or None
    except Exception:
        return None


def short_commit() -> str | None:
    commit = git_commit()
    return commit[:7] if commit else None


def deployment_timestamp() -> int | None:
    """When this revision was deployed, if the platform tells us. Railway
    does not expose a deployment timestamp as an environment variable, so
    this is usually None on Railway and the Control Center falls back to
    process start time, which it labels as such rather than presenting it
    as a deployment time."""
    raw = os.getenv("FOODLAND_DEPLOYED_AT", "").strip()
    if not raw:
        return None
    try:
        return int(float(raw))
    except ValueError:
        return None


def _catalog_fingerprint(product_ids: list[str]) -> str:
    digest = hashlib.sha256()
    for pid in product_ids:
        digest.update(str(pid).encode("utf-8"))
        digest.update(b"\x00")
    return digest.hexdigest()[:16]


_catalog_cache: dict[str, object] = {}


def catalog_snapshot(products: list | None, *, refreshed_at: int | None = None) -> dict:
    """Identity of the product catalog that answered this request.

    Hashes the ordered product id list rather than the whole feed: ids are
    what every recommendation, link and regression case is keyed on, and
    hashing full product dicts would make the fingerprint churn on every
    harmless price change - which would destroy its usefulness for
    "did the ASSORTMENT change between these two releases?".

    `version` is a human-readable `<count>-<hash>` so two snapshots can be
    compared at a glance in a release table.
    """
    if not products:
        return {
            "count": 0,
            "hash": None,
            "version": None,
            "refreshed_at": refreshed_at,
            "available": False,
        }

    ids = [str(getattr(p, "id", None) or (p.get("id") if isinstance(p, dict) else "")) for p in products]
    cache_key = f"{len(ids)}:{ids[0] if ids else ''}:{ids[-1] if ids else ''}:{refreshed_at or 0}"
    cached = _catalog_cache.get("key")
    if cached == cache_key and isinstance(_catalog_cache.get("value"), dict):
        return dict(_catalog_cache["value"])  # type: ignore[arg-type]

    fingerprint = _catalog_fingerprint(ids)
    value = {
        "count": len(ids),
        "hash": fingerprint,
        "version": f"{len(ids)}-{fingerprint}",
        "refreshed_at": refreshed_at,
        "available": True,
    }
    _catalog_cache["key"] = cache_key
    _catalog_cache["value"] = dict(value)
    return value


def knowledge_version(knowledge: dict | None) -> str | None:
    """The knowledge-base version string the data itself declares
    (`data/knowledge.json` -> `"version"`, e.g.
    `complete_v5_products_ai`). Reported verbatim, never normalised -
    an operator comparing two releases needs the publisher's own label."""
    if not isinstance(knowledge, dict):
        return None
    value = knowledge.get("version")
    return str(value) if value else None


def release_identity(
    *,
    products: list | None = None,
    knowledge: dict | None = None,
    feed_refreshed_at: int | None = None,
) -> dict:
    """The full identity block, as exposed by `/health` and attached to
    every V2.31 analytics record (the record carries the scalar fields;
    this dict is the operator-facing view)."""
    from app.analytics_time import timezone_source
    from app.traffic_origin import deployment_env

    return {
        "app_version": APP_VERSION,
        "git_commit": git_commit(),
        "git_commit_short": short_commit(),
        "deployment_env": deployment_env(),
        "deployed_at": deployment_timestamp(),
        "analytics_schema_version": ANALYTICS_SCHEMA_VERSION,
        "catalog": catalog_snapshot(products, refreshed_at=feed_refreshed_at),
        "knowledge_version": knowledge_version(knowledge),
        "display_timezone_source": timezone_source(),
    }
