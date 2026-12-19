"""
tests/test_analytics_foundation_v2_31a.py  -  V2.31a regression net for
the Analytics Foundation & Data Reliability stage.

Every test here pins a defect that was MEASURED at baseline (see
docs/v2_31/V2_31_BASELINE_AUDIT.md), not a hypothetical one. The ROOT-xx
ids below are that document's.
"""
from __future__ import annotations

import datetime as dt
import json
import os
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("RATE_LIMIT_PER_MINUTE", "100000")

from app import analytics_events as ev
from app import analytics_time as at
from app import analytics_window as aw
from app import traffic_origin as to
from app.analytics_provenance import AnalyticsProvenance, current, for_request, scope, set_language
from app.execution_context import (
    admin_test_context,
    customer_context,
    evaluation_context,
    learning_context,
    shadow_context,
)
from app.release_identity import ANALYTICS_SCHEMA_VERSION, APP_VERSION, catalog_snapshot, knowledge_version


def _utc(y, mo, d, h=12, mi=0) -> int:
    return int(dt.datetime(y, mo, d, h, mi, tzinfo=dt.timezone.utc).timestamp())


# --------------------------------------------------------------------------
# ROOT-03: timezone handling existed nowhere on the server side.
# --------------------------------------------------------------------------
class TestDisplayTimezone:
    def test_winter_is_cet_and_summer_is_cest(self):
        assert at.format_display(_utc(2026, 1, 15)).endswith("+01:00")
        assert at.format_display(_utc(2026, 7, 15)).endswith("+02:00")

    def test_dst_transitions_happen_at_01_00_utc(self):
        """The EU rule, and the one thing a hand-rolled fallback would get
        wrong: both 2026 transitions are at 01:00 UTC, not 02:00 local."""
        assert at.format_display(_utc(2026, 3, 29, 0, 59)).endswith("+01:00")
        assert at.format_display(_utc(2026, 3, 29, 1, 0)).endswith("+02:00")
        assert at.format_display(_utc(2026, 10, 25, 0, 59)).endswith("+02:00")
        assert at.format_display(_utc(2026, 10, 25, 1, 0)).endswith("+01:00")

    def test_daily_bucketing_uses_local_not_utc_day(self):
        """22:30 UTC on 15 July is already 16 July in Bratislava. Bucketing
        by `ts // 86400` - the obvious shortcut - would file it under the
        wrong day for every operator looking at the chart."""
        assert at.local_date(_utc(2026, 7, 15, 22, 30)) == "2026-07-16"

    def test_missing_timestamp_stays_missing(self):
        assert at.to_display(None) is None
        assert at.format_display(None) is None
        assert at.local_date(None) is None

    def test_local_day_arithmetic_survives_a_dst_boundary(self):
        """Plain epoch arithmetic lands on 23:00 or 01:00 local twice a
        year, silently making a '7 day' window 6d23h or 7d1h."""
        day_start = at.start_of_local_day(_utc(2026, 4, 2))
        seven_back = at.shift_local_days(day_start, -7)
        assert at.format_display(day_start) == "2026-04-02T00:00:00+02:00"
        assert at.format_display(seven_back) == "2026-03-26T00:00:00+01:00"

    def test_timezone_source_is_reported_not_assumed(self):
        assert at.timezone_source() in ("zoneinfo", "builtin_eu_rule")


# --------------------------------------------------------------------------
# ROOT-02 / ROOT-03: periods were rolling, capped at 90 days, defaulted
# differently per endpoint, and "all history" was inexpressible.
# --------------------------------------------------------------------------
class TestReportingWindow:
    NOW = _utc(2026, 12, 19, 22, 0)

    def test_all_history_is_expressible_and_unbounded(self):
        window = aw.resolve("all", now=self.NOW)
        assert window.start_ts is None
        assert window.is_unbounded
        assert window.boundary == aw.BOUNDARY_UNBOUNDED
        # A ten-year-old record is in range; nothing is clamped to 90 days.
        assert window.contains(_utc(2016, 1, 1))

    def test_multi_day_windows_are_calendar_aligned_to_local_midnight(self):
        window = aw.resolve("7d", now=self.NOW)
        assert at.format_display(window.start_ts) == "2026-12-13T00:00:00+01:00"
        assert at.format_display(window.end_ts) == "2026-12-20T00:00:00+01:00"
        assert window.boundary == aw.BOUNDARY_CALENDAR

    def test_identical_filters_are_reproducible_across_the_local_day(self):
        """Section 48: 'Identical filters return reproducible results.'
        Two requests hours apart on the same local day must describe the
        SAME interval - the old rolling `now - days*86400` could not."""
        early = aw.resolve("30d", now=_utc(2026, 12, 19, 6, 0))
        late = aw.resolve("30d", now=_utc(2026, 12, 19, 21, 30))
        assert (early.start_ts, early.end_ts) == (late.start_ts, late.end_ts)

    def test_24h_is_honestly_labelled_rolling(self):
        window = aw.resolve("24h", now=self.NOW)
        assert window.boundary == aw.BOUNDARY_ROLLING
        assert window.end_ts - window.start_ts == 86400

    def test_legacy_days_maps_onto_the_same_window_as_the_period_key(self):
        """Backward compatibility is proven, not asserted: a bookmarked
        `?days=7` URL and a new `?period=7d` request must be the same
        window, not two windows that merely agree today."""
        for days, period in ((7, "7d"), (14, "14d"), (30, "30d"), (60, "60d"), (90, "90d")):
            legacy = aw.resolve(days=days, now=self.NOW)
            canonical = aw.resolve(period, now=self.NOW)
            assert (legacy.start_ts, legacy.end_ts) == (canonical.start_ts, canonical.end_ts)
            assert legacy.period == canonical.period

    def test_a_period_beyond_90_days_is_no_longer_silently_clamped(self):
        window = aw.resolve(days=180, now=self.NOW)
        assert window.days == 180
        assert window.contains(_utc(2026, 8, 1))

    def test_zero_or_negative_days_is_rejected_not_defaulted_to_seven(self):
        for bad in (0, -1):
            with pytest.raises(aw.ReportingWindowError):
                aw.resolve(days=bad, now=self.NOW)

    def test_unknown_period_is_rejected_rather_than_coerced(self):
        with pytest.raises(aw.ReportingWindowError):
            aw.resolve("last-week", now=self.NOW)

    def test_custom_single_day_range_selects_that_whole_day(self):
        window = aw.resolve("custom", start="2026-12-01", end="2026-12-01", now=self.NOW)
        assert window.days == 1
        assert window.contains(_utc(2026, 12, 1, 10))
        # 22:30 UTC on 30 Nov is 23:30 LOCAL on 30 Nov - outside.
        # (23:30 UTC would already be 00:30 local on 1 Dec, i.e. inside:
        # the boundary is a local midnight, not a UTC one.)
        assert not window.contains(_utc(2026, 11, 30, 22, 30))
        assert window.contains(_utc(2026, 11, 30, 23, 30))
        assert not window.contains(_utc(2026, 12, 1, 23, 30))

    def test_custom_range_rejects_inverted_or_half_specified_bounds(self):
        with pytest.raises(aw.ReportingWindowError):
            aw.resolve("custom", start="2026-12-05", end="2026-12-01", now=self.NOW)
        with pytest.raises(aw.ReportingWindowError):
            aw.resolve("custom", start="2026-12-05", now=self.NOW)
        with pytest.raises(aw.ReportingWindowError):
            aw.resolve("7d", start="2026-12-01", end="2026-12-05", now=self.NOW)

    def test_future_timestamps_are_never_in_range(self):
        """A corrupt far-future `ts` must not appear in a report as though
        it had already happened - including under period=all."""
        future = _utc(2030, 1, 1)
        assert not aw.resolve("all", now=self.NOW).contains(future)
        assert not aw.resolve("90d", now=self.NOW).contains(future)

    def test_previous_window_is_adjacent_equal_length_and_non_overlapping(self):
        window = aw.resolve("7d", now=self.NOW)
        previous = aw.previous_window(window)
        assert previous is not None
        assert previous.end_ts == window.start_ts
        assert previous.end_ts - previous.start_ts == window.end_ts - window.start_ts

    def test_previous_window_of_all_history_is_none_not_an_empty_window(self):
        """An empty comparison window would render as a 100 % decline;
        'not applicable' is the truthful answer."""
        assert aw.previous_window(aw.resolve("all", now=self.NOW)) is None

    def test_window_describes_itself_in_every_payload(self):
        payload = aw.resolve("14d", now=self.NOW).as_dict()
        for key in ("period", "label", "start_ts", "end_ts", "start_display", "end_display", "boundary", "days", "timezone"):
            assert key in payload
        assert payload["timezone"] == "Europe/Bratislava"

    def test_none_timestamp_is_not_a_member_of_any_window(self):
        assert not aw.resolve("all", now=self.NOW).contains(None)


# --------------------------------------------------------------------------
# ROOT-04 / Section 8: canonical traffic origin.
# --------------------------------------------------------------------------
class TestTrafficOrigin:
    def test_customer_traffic_is_only_a_real_customer_in_production(self):
        assert to.classify(customer_context(), env="production") == to.REAL_CUSTOMER
        assert to.classify(customer_context(), env="staging") == to.DEVELOPMENT_TEST
        assert to.classify(customer_context(), env="development") == to.DEVELOPMENT_TEST

    def test_harness_modes_map_to_their_own_categories(self):
        assert to.classify(evaluation_context(), env="production") == to.GOLDEN_EVALUATION
        assert to.classify(learning_context(), env="production") == to.AUTOMATED_TRAFFIC
        assert to.classify(shadow_context(), env="production") == to.AUTOMATED_TRAFFIC
        assert to.classify(admin_test_context(), env="production") == to.PRODUCTION_SMOKE
        assert to.classify(admin_test_context(), env="development") == to.ADMIN_TEST

    def test_a_client_cannot_claim_an_origin_without_an_admin_scope(self):
        assert (
            to.classify(customer_context(), declared_origin="ADMIN_TEST", env="production")
            == to.REAL_CUSTOMER
        )

    def test_an_authenticated_admin_may_declare_a_test_origin(self):
        assert (
            to.classify(customer_context(), admin_scope="OPERATIONS", declared_origin="PRODUCTION_SMOKE", env="production")
            == to.PRODUCTION_SMOKE
        )

    def test_nobody_may_ever_claim_to_be_a_real_customer(self):
        """REAL_CUSTOMER is derived, never declared - not even with a
        PROMOTION-scope token."""
        assert to.REAL_CUSTOMER not in to.ADMIN_DECLARABLE_ORIGINS
        assert (
            to.classify(evaluation_context(), admin_scope="PROMOTION", declared_origin="REAL_CUSTOMER", env="production")
            == to.GOLDEN_EVALUATION
        )

    def test_a_record_without_provenance_is_unknown_never_a_customer(self):
        """The single most important rule in this stage: every pre-V2.31
        question-analytics row has no provenance at all, and counting
        those as customers is what made the December audit unverifiable."""
        assert to.classify_record({"ts": 1, "message": "ryza"}) == to.UNKNOWN_ORIGIN
        assert to.is_confirmed_customer({"ts": 1}) is False

    def test_legacy_execution_context_field_still_classifies(self):
        assert to.classify_record({"execution_context": "CUSTOMER"}) == to.REAL_CUSTOMER
        assert to.classify_record({"execution_context": "EVALUATION"}) == to.GOLDEN_EVALUATION
        assert to.classify_record({"execution_context": "SHADOW"}) == to.AUTOMATED_TRAFFIC

    def test_stored_origin_wins_over_legacy_field(self):
        record = {"traffic_origin": "PRODUCTION_SMOKE", "execution_context": "CUSTOMER"}
        assert to.classify_record(record) == to.PRODUCTION_SMOKE

    def test_an_unrecognised_stored_origin_degrades_to_unknown(self):
        assert to.classify_record({"traffic_origin": "VIP_CUSTOMER"}) == to.UNKNOWN_ORIGIN

    def test_breakdown_lists_every_canonical_origin_including_zeros(self):
        counts = to.origin_breakdown([{"traffic_origin": "REAL_CUSTOMER"}])
        assert set(counts) == set(to.TRAFFIC_ORIGINS)
        assert counts["REAL_CUSTOMER"] == 1
        assert counts["ADMIN_TEST"] == 0

    def test_provenance_summary_flags_unreliable_customer_statistics(self):
        mixed = [{"traffic_origin": "REAL_CUSTOMER"}, {"ts": 1}]
        summary = to.provenance_summary(mixed)
        assert summary["confirmed_customer"] == 1
        assert summary["unknown_origin"] == 1
        assert summary["customer_only_reliable"] is False

        clean = to.provenance_summary([{"traffic_origin": "REAL_CUSTOMER"}])
        assert clean["customer_only_reliable"] is True

    def test_empty_window_is_not_claimed_to_be_reliable(self):
        assert to.provenance_summary([])["customer_only_reliable"] is False

    def test_filtering_by_none_means_raw_traffic(self):
        records = [{"traffic_origin": "REAL_CUSTOMER"}, {"traffic_origin": "ADMIN_TEST"}]
        assert len(to.filter_by_origins(records, None)) == 2
        assert len(to.filter_by_origins(records, to.CONFIRMED_CUSTOMER_ORIGINS)) == 1

    def test_deployment_env_defaults_to_development_not_production(self, monkeypatch):
        """Under-claiming customers on an unconfigured host is the safe
        direction; over-claiming is the failure mode being fixed."""
        monkeypatch.delenv("FOODLAND_DEPLOYMENT_ENV", raising=False)
        monkeypatch.delenv("RAILWAY_ENVIRONMENT_NAME", raising=False)
        assert to.deployment_env() == to.ENV_DEVELOPMENT

    def test_railway_environment_name_is_honoured(self, monkeypatch):
        monkeypatch.delenv("FOODLAND_DEPLOYMENT_ENV", raising=False)
        monkeypatch.setenv("RAILWAY_ENVIRONMENT_NAME", "production")
        assert to.is_production_env() is True


# --------------------------------------------------------------------------
# ROOT-06 / Section 10: canonical events and idempotency.
# --------------------------------------------------------------------------
class TestCanonicalEventModel:
    def test_every_live_event_name_maps_to_a_canonical_name(self):
        """The names actually observed in the December production audit."""
        for observed in ("search_submit", "impression", "click", "add_to_cart_attempt", "add_to_cart_confirmed", "feedback"):
            assert ev.canonical_event_name(observed) in ev.CANONICAL_EVENTS

    def test_every_event_request_literal_is_mapped(self):
        """Nothing the API accepts may be unmappable - an unmapped event
        would silently vanish from every report."""
        import app.main as m

        literals = m.EventRequest.model_fields["event_type"].annotation.__args__
        for literal in literals:
            assert ev.canonical_event_name(literal) is not None, literal

    def test_unknown_names_are_not_coerced_into_a_neighbour(self):
        assert ev.canonical_event_name("purchase") is None
        assert ev.canonical_event_name("") is None

    def test_legacy_add_to_cart_counts_as_an_attempt_never_a_confirmation(self):
        assert ev.canonical_event_name("add_to_cart") == ev.ADD_TO_CART_ATTEMPT

    def test_duplicate_event_ids_do_not_inflate_metrics(self):
        records = [
            {"event_type": "click", "event_id": "e1"},
            {"event_type": "click", "event_id": "e1"},
            {"event_type": "click", "event_id": "e2"},
        ]
        kept, removed = ev.deduplicate(records)
        assert len(kept) == 2
        assert removed == 1

    def test_records_without_an_event_id_are_never_collapsed(self):
        """Two genuine impressions of the same product are
        indistinguishable without an id; collapsing them would
        under-count real behaviour."""
        records = [{"event_type": "impression"}, {"event_type": "impression"}]
        kept, removed = ev.deduplicate(records)
        assert len(kept) == 2
        assert removed == 0

    def test_write_guard_suppresses_a_repeat_within_one_process(self):
        guard = ev.EventWriteGuard(capacity=4)
        assert guard.seen_before("a") is False
        assert guard.seen_before("a") is True
        assert guard.seen_before(None) is False
        assert guard.seen_before("") is False

    def test_write_guard_is_bounded(self):
        guard = ev.EventWriteGuard(capacity=2)
        guard.seen_before("a")
        guard.seen_before("b")
        guard.seen_before("c")  # evicts "a"
        assert guard.seen_before("a") is False

    def test_funnel_distinguishes_attempts_from_confirmations(self):
        records = [
            {"event_type": "impression", "event_id": "i1"},
            {"event_type": "impression", "event_id": "i2"},
            {"event_type": "click", "event_id": "c1"},
            {"event_type": "add_to_cart_attempt", "event_id": "a1"},
            {"event_type": "add_to_cart_confirmed", "event_id": "k1"},
        ]
        funnel = ev.commerce_funnel(records)
        assert funnel["counts"][ev.ADD_TO_CART_ATTEMPT] == 1
        assert funnel["counts"][ev.ADD_TO_CART_CONFIRMED] == 1
        assert funnel["click_through_rate"] == pytest.approx(0.5)
        assert funnel["click_through_rate_denominator"] == 2

    def test_funnel_reports_none_not_zero_for_an_empty_denominator(self):
        funnel = ev.commerce_funnel([])
        assert funnel["click_through_rate"] is None
        assert funnel["cart_confirmation_rate"] is None

    def test_purchases_are_never_inferred_from_cart_events(self):
        records = [{"event_type": "add_to_cart_confirmed", "event_id": "k1"}, {"event_type": "conversion", "event_id": "x1"}]
        funnel = ev.commerce_funnel(records)
        assert funnel["verified_purchases"] is None
        assert funnel["purchase_integration_available"] is False
        assert funnel["revenue"] is None
        assert funnel["counts"][ev.CONVERSION_SIGNAL_UNVERIFIED] == 1

    def test_uninstrumented_events_are_declared_not_reported_as_zero(self):
        counts = ev.event_counts([])
        for name in ev.UNINSTRUMENTED_EVENTS:
            assert name not in counts
        assert ev.CONVERSATION_CONTEXT_FAILURE in ev.commerce_funnel([])["uninstrumented_events"]

    def test_normalize_record_never_mutates_the_stored_record(self):
        original = {"event_type": "click", "event_id": "e1"}
        normalized = ev.normalize_record(original)
        assert "canonical_event_type" not in original
        assert normalized["canonical_event_type"] == ev.PRODUCT_CLICKED


# --------------------------------------------------------------------------
# BASELINE-01 / Section 40: release identity.
# --------------------------------------------------------------------------
class TestReleaseIdentity:
    def test_catalog_snapshot_is_stable_for_the_same_assortment(self):
        products = [{"id": "FL_1"}, {"id": "FL_2"}]
        first = catalog_snapshot(products)
        second = catalog_snapshot(list(products))
        assert first["version"] == second["version"]
        assert first["count"] == 2

    def test_catalog_snapshot_changes_when_the_assortment_changes(self):
        base = catalog_snapshot([{"id": "FL_1"}, {"id": "FL_2"}])
        changed = catalog_snapshot([{"id": "FL_1"}, {"id": "FL_3"}])
        assert base["version"] != changed["version"]

    def test_missing_catalog_is_unavailable_not_an_invented_version(self):
        empty = catalog_snapshot([])
        assert empty["available"] is False
        assert empty["version"] is None

    def test_knowledge_version_is_reported_verbatim_or_none(self):
        assert knowledge_version({"version": "complete_v5_products_ai"}) == "complete_v5_products_ai"
        assert knowledge_version({}) is None
        assert knowledge_version(None) is None

    def test_health_exposes_a_verifiable_release_block(self):
        """BASELINE-01: at audit time /health carried no version, commit,
        catalog identity or analytics schema version at all, which is
        precisely why the deployed revision could not be established."""
        import app.main as m

        release = m.health()["release"]
        assert release["app_version"] == APP_VERSION
        assert release["analytics_schema_version"] == ANALYTICS_SCHEMA_VERSION
        assert release["catalog"]["count"] == len(m.products)
        assert "git_commit" in release and "deployment_env" in release


# --------------------------------------------------------------------------
# ROOT-04: provenance binding, including isolation.
# --------------------------------------------------------------------------
class TestProvenanceBinding:
    def test_unbound_provenance_is_unknown_origin(self):
        assert current().traffic_origin == to.UNKNOWN_ORIGIN

    def test_scope_binds_and_always_unbinds(self):
        provenance = for_request(customer_context(), catalog_version="2140-abc")
        with scope(provenance):
            assert current().catalog_version == "2140-abc"
        assert current().catalog_version is None

    def test_scope_unbinds_even_when_the_request_raises(self):
        """Load-bearing: these run on pooled worker threads, so a leaked
        value would follow into an unrelated later request."""
        with pytest.raises(RuntimeError):
            with scope(AnalyticsProvenance(traffic_origin=to.REAL_CUSTOMER)):
                raise RuntimeError("boom")
        assert current().traffic_origin == to.UNKNOWN_ORIGIN

    def test_set_language_outside_a_scope_cannot_leak_into_the_default(self):
        set_language("de")
        assert current().language is None

    def test_record_fields_cover_every_required_provenance_key(self):
        fields = AnalyticsProvenance().as_record_fields()
        for key in (
            "traffic_origin", "execution_context", "language", "app_version",
            "git_commit", "catalog_version", "knowledge_version",
            "analytics_schema_version",
        ):
            assert key in fields


class TestQuestionAnalyticsCarryProvenance:
    def test_a_customer_question_records_origin_language_and_version(self, tmp_path, monkeypatch):
        import app.main as m
        from app.advisor_engine import AdvisorRequest, advisor_engine

        log_path = tmp_path / "questions.jsonl"
        monkeypatch.setenv("ANALYTICS_LOG_PATH", str(log_path))
        monkeypatch.setenv("FOODLAND_DEPLOYMENT_ENV", "production")
        advisor_engine.run(
            AdvisorRequest(message="ryza", session_id="v231a-prov-1", client_key="k"),
            customer_context(),
        )
        record = json.loads(log_path.read_text(encoding="utf-8").strip().splitlines()[0])
        assert record["traffic_origin"] == to.REAL_CUSTOMER
        assert record["execution_context"] == "CUSTOMER"
        assert record["language"] == "sk"
        assert record["app_version"] == APP_VERSION
        assert record["analytics_schema_version"] == ANALYTICS_SCHEMA_VERSION
        assert record["catalog_version"].startswith(f"{len(m.products)}-")
        assert record["knowledge_version"] == knowledge_version(m.knowledge)
        assert record["interaction_id"]

    def test_non_production_customer_traffic_is_not_labelled_a_real_customer(self, tmp_path, monkeypatch):
        from app.advisor_engine import AdvisorRequest, advisor_engine

        log_path = tmp_path / "questions.jsonl"
        monkeypatch.setenv("ANALYTICS_LOG_PATH", str(log_path))
        monkeypatch.setenv("FOODLAND_DEPLOYMENT_ENV", "development")
        advisor_engine.run(
            AdvisorRequest(message="ryza", session_id="v231a-prov-2", client_key="k"),
            customer_context(),
        )
        record = json.loads(log_path.read_text(encoding="utf-8").strip().splitlines()[0])
        assert record["traffic_origin"] == to.DEVELOPMENT_TEST
        assert to.is_confirmed_customer(record) is False


# --------------------------------------------------------------------------
# ROOT-05: the hardcoded zero that made every recipe turn a no-result.
# --------------------------------------------------------------------------
class TestRecipeShoppingNoResultArtifact:
    """At baseline, app/workflow_executor.py logged `matches_count=0` for
    the recipe shopping workflow in both its primary and its follow-up
    branch, while `is_no_result_event()` counts any recipe_to_products
    record with matches_count == 0 as a no-result. Every successful
    recipe shopping turn was therefore recorded as a customer-facing
    failure - the cause of '31 no-results out of 31 recipe_to_products
    questions' in the December 2026 production audit."""

    QUESTION = "Chcem robit Pad Thai pre 6. Co potrebujem?"

    def _run(self, tmp_path, monkeypatch, session_id: str) -> tuple[dict, dict]:
        from app.advisor_engine import AdvisorRequest, advisor_engine

        log_path = tmp_path / "questions.jsonl"
        monkeypatch.setenv("ANALYTICS_LOG_PATH", str(log_path))
        response = advisor_engine.run(
            AdvisorRequest(message=self.QUESTION, session_id=session_id, client_key="k"),
            customer_context(),
        )
        lines = log_path.read_text(encoding="utf-8").strip().splitlines()
        assert len(lines) == 1, "the one-analytics-line-per-turn invariant must hold"
        return response, json.loads(lines[0])

    def test_recipe_shopping_still_recommends_products(self, tmp_path, monkeypatch):
        response, _ = self._run(tmp_path, monkeypatch, "v231a-recipe-shape")
        assert response["intent"] == "recipe_to_products"
        assert len(response["products"]) > 0

    def test_matches_count_reflects_what_the_customer_was_shown(self, tmp_path, monkeypatch):
        response, record = self._run(tmp_path, monkeypatch, "v231a-recipe-count")
        assert record["intent"] == "recipe_to_products"
        assert record["matches_count"] == len(response["products"])
        assert record["matches_count"] > 0

    def test_a_successful_recipe_turn_is_no_longer_counted_as_a_no_result(self, tmp_path, monkeypatch):
        import app.main as m

        _, record = self._run(tmp_path, monkeypatch, "v231a-recipe-noresult")
        assert m.is_no_result_event(record) is False

    def test_recipe_analytics_record_is_correlatable(self, tmp_path, monkeypatch):
        """Both recipe branches also omitted interaction_id at baseline,
        which broke the join to the search-quality trace and to the
        recorded customer-visible answer."""
        response, record = self._run(tmp_path, monkeypatch, "v231a-recipe-corr")
        assert record["interaction_id"] == response["interaction_id"]


class TestEveryBranchIsCorrelatable:
    """Section 9 requires a message id on every captured interaction. Seven
    workflow_executor handlers (allergen_safety, missing_composition, faq,
    random_recipe, reset, out_of_domain, category_discovery) logged without
    one at baseline."""

    @pytest.mark.parametrize(
        "question",
        [
            "doprava zadarmo",                 # faq
            "mam alergiu na soju",             # allergen_safety
            "zabudni na to",                   # reset
            "predavate bicykle",               # out_of_domain
        ],
    )
    def test_analytics_record_carries_the_response_interaction_id(self, tmp_path, monkeypatch, question):
        from app.advisor_engine import AdvisorRequest, advisor_engine

        log_path = tmp_path / "questions.jsonl"
        monkeypatch.setenv("ANALYTICS_LOG_PATH", str(log_path))
        response = advisor_engine.run(
            AdvisorRequest(message=question, session_id=f"v231a-corr-{abs(hash(question))}", client_key="k"),
            customer_context(),
        )
        lines = log_path.read_text(encoding="utf-8").strip().splitlines()
        assert len(lines) == 1
        record = json.loads(lines[0])
        assert record["interaction_id"] == response["interaction_id"], question


class TestEventProvenance:
    def test_a_logged_event_carries_a_server_derived_origin(self, tmp_path, monkeypatch):
        import app.main as m

        log_path = tmp_path / "events.jsonl"
        monkeypatch.setenv("EVENTS_LOG_PATH", str(log_path))
        monkeypatch.setenv("FOODLAND_DEPLOYMENT_ENV", "production")
        m._EVENT_WRITE_GUARD.reset()
        m.log_event(
            m.EventRequest(session_id="s1", event_type="click", product_sku="FL_1", event_id="evt-origin-1"),
            "client-key",
            execution_context=customer_context(),
        )
        record = json.loads(log_path.read_text(encoding="utf-8").strip().splitlines()[0])
        assert record["traffic_origin"] == to.REAL_CUSTOMER
        assert record["execution_context"] == "CUSTOMER"
        assert record["analytics_schema_version"] == ANALYTICS_SCHEMA_VERSION

    def test_a_repeated_event_id_is_not_written_twice_by_this_process(self, tmp_path, monkeypatch):
        import app.main as m

        log_path = tmp_path / "events.jsonl"
        monkeypatch.setenv("EVENTS_LOG_PATH", str(log_path))
        m._EVENT_WRITE_GUARD.reset()
        request = m.EventRequest(session_id="s1", event_type="click", product_sku="FL_1", event_id="evt-dupe-1")
        m.log_event(request, "client-key", execution_context=customer_context())
        m.log_event(request, "client-key", execution_context=customer_context())
        assert len(log_path.read_text(encoding="utf-8").strip().splitlines()) == 1

    def test_events_without_an_id_are_still_all_written(self, tmp_path, monkeypatch):
        import app.main as m

        log_path = tmp_path / "events.jsonl"
        monkeypatch.setenv("EVENTS_LOG_PATH", str(log_path))
        m._EVENT_WRITE_GUARD.reset()
        for _ in range(3):
            m.log_event(
                m.EventRequest(session_id="s1", event_type="impression", product_sku="FL_1"),
                "client-key",
                execution_context=customer_context(),
            )
        assert len(log_path.read_text(encoding="utf-8").strip().splitlines()) == 3
