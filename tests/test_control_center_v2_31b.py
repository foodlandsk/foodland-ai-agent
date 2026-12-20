"""
tests/test_control_center_v2_31b.py  -  V2.31b regression net for the
Foodland AI Control Center API.

Covers the dashboard contract the V2.31 brief makes testable: one window
definition shared by every section AND every export (ROOT-01/ROOT-02),
provenance that never silently promotes an unknown record to a customer
(ROOT-04), conversations joined to the answer the customer actually saw
(ROOT-07), unavailable-not-zero, server-side pagination, admin
authorization, and CSV formula-injection protection.
"""
from __future__ import annotations

import json
import os
import shutil
import sys
from functools import lru_cache
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("RATE_LIMIT_PER_MINUTE", "100000")

import app.main as m
from app import intelligence_export as export_mod
from app import quality_review as qr
from app import traffic_origin as to

client = TestClient(m.app)

READ_TOKEN = "v231b-read-token"
OPS_TOKEN = "v231b-ops-token"
READ_HEADERS = {"x-admin-token": READ_TOKEN}
OPS_HEADERS = {"x-admin-token": OPS_TOKEN}

INTELLIGENCE_SECTIONS = (
    "filters", "overview", "conversations", "quality", "commerce", "demand",
    "recipes", "faq", "languages", "releases", "alerts", "system",
)

#: Sections that take the shared global filters and therefore must echo a
#: resolved window. `filters` and `system` describe the server itself, not
#: a reporting period.
WINDOWED_SECTIONS = tuple(s for s in INTELLIGENCE_SECTIONS if s not in ("filters", "system"))


#: The analytics streams this suite isolates per test.
_STREAM_FILES = (
    ("ANALYTICS_LOG_PATH", "question_analytics.jsonl"),
    ("EVENTS_LOG_PATH", "events.jsonl"),
    ("ERROR_LOG_PATH", "backend_errors.jsonl"),
    ("CUSTOMER_AUDIT_LOG_PATH", "customer_audit.jsonl"),
    ("RECOMMENDATION_DECISIONS_LOG_PATH", "recommendation_decisions.jsonl"),
    ("QUALITY_REVIEW_LOG_PATH", "quality_reviews.jsonl"),
)

#: Turns pushed through the REAL /chat pipeline to seed the streams -
#: deliberately real records rather than hand-written fixture rows, so
#: these API tests exercise exactly what production would produce.
_SEED_QUESTIONS = (
    "mate ryzu",
    "Chcem robit Pad Thai pre 6. Co potrebujem?",
    "Mate kansui?",
    "doprava zadarmo",
    "Potrebujem stornovat objednavku",
)

_SEED_EVENTS = (
    {"event_type": "impression", "product_sku": "FL_1", "event_id": "v231b-e1"},
    {"event_type": "impression", "product_sku": "FL_1", "event_id": "v231b-e1"},  # duplicate
    {"event_type": "click", "product_sku": "FL_1", "event_id": "v231b-e2"},
    {"event_type": "add_to_cart_attempt", "product_sku": "FL_1", "event_id": "v231b-e3"},
    {"event_type": "add_to_cart_confirmed", "product_sku": "FL_1", "event_id": "v231b-e4"},
)


@pytest.fixture(scope="module")
def _seeded_streams(tmp_path_factory) -> Path:
    """Run the seed traffic through the real pipeline exactly ONCE.

    The per-test fixture below copies the resulting files into its own
    isolated directory. Fidelity is unchanged - every record was still
    produced by the real `/chat` and `/events` path - but the pipeline is
    invoked five times for the whole module instead of five times per
    test, which for ~180 tests is the difference between a few seconds
    and several minutes."""
    seed_dir = tmp_path_factory.mktemp("v231b-seed")
    with pytest.MonkeyPatch.context() as mp:
        for var, filename in _STREAM_FILES:
            mp.setenv(var, str(seed_dir / filename))
        mp.setenv("ADMIN_READ_TOKEN", READ_TOKEN)
        mp.setenv("ADMIN_OPERATIONS_TOKEN", OPS_TOKEN)
        mp.setenv("FOODLAND_DEPLOYMENT_ENV", "production")
        m._EVENT_WRITE_GUARD.reset()
        for index, question in enumerate(_SEED_QUESTIONS):
            client.post("/chat", json={"message": question, "session_id": f"v231b-{index}", "limit": 5})
        for event in _SEED_EVENTS:
            client.post("/events", json={"session_id": "v231b-events", **event})
    return seed_dir


@pytest.fixture
def control_center(_seeded_streams, tmp_path, monkeypatch):
    """An isolated Control Center: this test's own copy of the seeded
    analytics streams, so a test that writes (a review, a new chat turn)
    cannot affect any other."""
    for var, filename in _STREAM_FILES:
        source = _seeded_streams / filename
        target = tmp_path / filename
        if source.exists():
            shutil.copyfile(source, target)
        monkeypatch.setenv(var, str(target))
    monkeypatch.setenv("ADMIN_READ_TOKEN", READ_TOKEN)
    monkeypatch.setenv("ADMIN_OPERATIONS_TOKEN", OPS_TOKEN)
    monkeypatch.setenv("FOODLAND_DEPLOYMENT_ENV", "production")
    m._EVENT_WRITE_GUARD.reset()
    return tmp_path


@lru_cache(maxsize=4)
def _read_dashboard(filename: str) -> str:
    return (Path(m.__file__).parent / filename).read_text(encoding="utf-8")


def _get(section: str, **params):
    return client.get(f"/admin/intelligence/{section}", headers=READ_HEADERS, params=params)


# --------------------------------------------------------------------------
# Authorization (Section 45)
# --------------------------------------------------------------------------
class TestAuthorization:
    @pytest.mark.parametrize("section", INTELLIGENCE_SECTIONS)
    def test_no_section_is_publicly_readable(self, control_center, section):
        assert client.get(f"/admin/intelligence/{section}").status_code == 401

    @pytest.mark.parametrize("section", INTELLIGENCE_SECTIONS)
    def test_a_wrong_token_is_rejected(self, control_center, section):
        response = client.get(
            f"/admin/intelligence/{section}", headers={"x-admin-token": "not-the-token"}
        )
        assert response.status_code == 401

    def test_export_is_not_publicly_readable(self, control_center):
        assert client.get(
            "/admin/intelligence/export", params={"report": "conversations"}
        ).status_code == 401

    def test_recording_a_review_needs_more_than_read_scope(self, control_center):
        response = client.post(
            "/admin/intelligence/quality/reviews",
            headers=READ_HEADERS,
            json={
                "interaction_id": "x1", "classification": "CORRECT",
                "severity": "LOW", "reviewer": "auditor",
            },
        )
        assert response.status_code == 403

    def test_recording_a_review_does_not_need_promotion_scope(self, control_center):
        """A review can never change what is live for customers, so it must
        not require the scope that can."""
        response = client.post(
            "/admin/intelligence/quality/reviews",
            headers=OPS_HEADERS,
            json={
                "interaction_id": "x1", "classification": "CORRECT",
                "severity": "LOW", "reviewer": "auditor",
            },
        )
        assert response.status_code == 200
        assert response.json()["changes_production"] is False

    def test_endpoints_hide_themselves_when_admin_auth_is_unconfigured(self, tmp_path, monkeypatch):
        """Pre-existing behaviour of every /admin route: 404, not 401, when
        nobody has provisioned any admin token."""
        for var in ("ADMIN_READ_TOKEN", "ADMIN_ANALYTICS_TOKEN", "ADMIN_OPERATIONS_TOKEN",
                    "ADMIN_RELOAD_TOKEN", "ADMIN_PROMOTION_TOKEN"):
            monkeypatch.delenv(var, raising=False)
        assert client.get("/admin/intelligence/overview").status_code == 404


# --------------------------------------------------------------------------
# One window definition (ROOT-01 / ROOT-02)
# --------------------------------------------------------------------------
class TestSharedWindowSemantics:
    @pytest.mark.parametrize("section", WINDOWED_SECTIONS)
    def test_every_section_echoes_the_window_it_used(self, control_center, section):
        payload = _get(section, period="7d").json()
        assert payload["window"]["period"] == "7d"
        assert payload["window"]["timezone"] == "Europe/Bratislava"
        assert payload["window"]["start_display"] and payload["window"]["end_display"]

    def test_all_sections_resolve_the_same_bounds_for_the_same_filter(self, control_center):
        """The structural fix for 'two sections of the same dashboard
        disagree about the period': they cannot, because they share one
        resolver."""
        windows = {
            section: _get(section, period="30d").json()["window"]
            for section in WINDOWED_SECTIONS
        }
        bounds = {(w["start_ts"], w["end_ts"]) for w in windows.values()}
        assert len(bounds) == 1, f"sections disagree about the window: {windows}"

    def test_an_invalid_period_is_rejected_not_silently_defaulted(self, control_center):
        response = _get("overview", period="last-week")
        assert response.status_code == 400
        assert "unknown period" in response.json()["detail"]

    def test_an_invalid_view_is_rejected(self, control_center):
        assert _get("overview", view="everything").status_code == 400

    def test_an_invalid_traffic_origin_is_rejected(self, control_center):
        assert _get("overview", traffic_origin="VIP").status_code == 400

    def test_all_history_is_reachable_through_the_api(self, control_center):
        window = _get("overview", period="all").json()["window"]
        assert window["start_ts"] is None
        assert window["boundary"] == "unbounded"

    def test_legacy_days_parameter_still_works(self, control_center):
        legacy = _get("overview", days=7).json()["window"]
        canonical = _get("overview", period="7d").json()["window"]
        assert (legacy["start_ts"], legacy["end_ts"]) == (canonical["start_ts"], canonical["end_ts"])

    def test_custom_range_requires_both_bounds(self, control_center):
        assert _get("overview", period="custom", start="2026-12-01").status_code == 400

    def test_previous_window_is_reported_for_comparison(self, control_center):
        payload = _get("overview", period="7d").json()
        assert payload["previous_window"]["end_ts"] == payload["window"]["start_ts"]

    def test_previous_window_is_null_for_all_history(self, control_center):
        assert _get("overview", period="all").json()["previous_window"] is None


# --------------------------------------------------------------------------
# Provenance (ROOT-04)
# --------------------------------------------------------------------------
class TestProvenanceIsAlwaysDisclosed:
    @pytest.mark.parametrize("section", WINDOWED_SECTIONS)
    def test_every_section_carries_a_provenance_block(self, control_center, section):
        provenance = _get(section, period="30d").json()["provenance"]
        for key in ("total_records", "confirmed_customer", "unknown_origin",
                    "customer_only_reliable", "by_origin"):
            assert key in provenance

    def test_customer_view_is_the_default(self, control_center):
        assert _get("overview", period="30d").json()["view"] == "customer"

    def test_raw_view_counts_at_least_as_much_as_customer_view(self, control_center):
        customer = _get("overview", period="30d", view="customer").json()["metrics"]
        raw = _get("overview", period="30d", view="raw").json()["metrics"]
        assert raw["questions_total"] >= customer["questions_total"]

    def test_unknown_origin_records_are_not_counted_as_customers(self, control_center, tmp_path):
        """A hand-appended pre-V2.31 row (no provenance at all) must raise
        the raw count and the unknown count, and must NOT raise the
        confirmed-customer count."""
        before = _get("overview", period="30d", view="customer").json()["metrics"]
        before_raw = _get("overview", period="30d", view="raw").json()["metrics"]
        import time

        with (tmp_path / "question_analytics.jsonl").open("a", encoding="utf-8") as handle:
            handle.write(json.dumps({
                "ts": int(time.time()), "client_hash": "legacy", "message": "stara otazka",
                "matches_count": 0, "intent": "product_search", "session_id": "legacy-1",
            }) + "\n")
        after = _get("overview", period="30d", view="customer").json()["metrics"]
        after_raw = _get("overview", period="30d", view="raw").json()["metrics"]
        payload = _get("overview", period="30d").json()
        assert after["questions_total"] == before["questions_total"]
        assert after_raw["questions_total"] == before_raw["questions_total"] + 1
        assert payload["provenance"]["unknown_origin"] >= 1
        assert payload["provenance"]["customer_only_reliable"] is False

    def test_every_canonical_origin_is_listed(self, control_center):
        breakdown = _get("overview", period="30d").json()["provenance"]["by_origin"]
        assert set(breakdown) == set(to.TRAFFIC_ORIGINS)


# --------------------------------------------------------------------------
# Executive Overview (Section 15)
# --------------------------------------------------------------------------
class TestExecutiveOverview:
    def test_rates_ship_their_denominators(self, control_center):
        metrics = _get("overview", period="30d").json()["metrics"]
        assert "no_result_rate_total_denominator" in metrics
        assert "no_result_rate_confirmed_customer_denominator" in metrics

    def test_verified_purchases_are_unavailable_not_zero(self, control_center):
        """Section 15/48: no order, payment or fulfilment integration
        exists, so a purchase cannot be observed."""
        purchases = _get("overview", period="30d").json()["verified_purchases"]
        assert purchases["available"] is False
        assert purchases["value"] is None
        assert purchases["reason"]

    def test_commerce_block_never_infers_revenue(self, control_center):
        commerce = _get("overview", period="30d").json()["commerce"]
        assert commerce["verified_purchases"] is None
        assert commerce["revenue"] is None
        assert commerce["purchase_integration_available"] is False

    def test_latency_is_reported_with_its_sample_size(self, control_center):
        latency = _get("overview", period="30d").json()["latency"]
        assert "sample_size" in latency
        for key in ("mean_ms", "median_ms", "p95_ms"):
            assert "available" in latency[key]

    def test_latency_is_unavailable_rather_than_zero_when_unmeasured(self, control_center):
        latency = _get("overview", period="24h", view="tests").json()["latency"]
        if latency["sample_size"] == 0:
            assert latency["p95_ms"]["available"] is False
            assert latency["p95_ms"]["value"] is None
            assert latency["p95_ms"]["reason"]

    def test_daily_series_is_bucketed_by_local_date(self, control_center):
        for bucket in _get("overview", period="30d").json()["daily"]:
            assert len(bucket["date"]) == 10 and bucket["date"][4] == "-"

    def test_a_release_identity_is_attached(self, control_center):
        release = _get("overview", period="30d").json()["release"]
        assert release["app_version"]
        assert release["catalog"]["count"] == len(m.products)


# --------------------------------------------------------------------------
# Conversation Explorer (Section 16, ROOT-07)
# --------------------------------------------------------------------------
class TestConversationExplorer:
    def test_rows_carry_the_actual_customer_visible_answer(self, control_center):
        rows = _get("conversations", period="30d").json()["page"]["rows"]
        assert rows, "the fixture pushed real turns through /chat"
        recorded = [r for r in rows if r["answer_availability"] == "recorded"]
        assert recorded, "answers are recorded by customer_audit for CUSTOMER traffic"
        assert all(r["answer"] for r in recorded)

    def test_unrecorded_answers_are_distinguishable_from_unanswered_questions(self, control_center, tmp_path):
        """Section 16 requires these to stay two different things. They are
        two different FIELDS here, never one conflated flag."""
        import time

        with (tmp_path / "question_analytics.jsonl").open("a", encoding="utf-8") as handle:
            handle.write(json.dumps({
                "ts": int(time.time()), "client_hash": "legacy", "message": "stara otazka bez odpovede",
                "matches_count": 0, "intent": "product_search", "session_id": "legacy-2",
                "traffic_origin": "REAL_CUSTOMER",
            }) + "\n")
        rows = _get("conversations", period="30d").json()["page"]["rows"]
        orphan = next(r for r in rows if r["question"] == "stara otazka bez odpovede")
        assert orphan["answer_availability"] == "not_recorded"
        assert orphan["answer"] is None
        assert orphan["is_no_result"] is True  # separate, independent field

    def test_no_answer_is_ever_reconstructed(self, control_center, tmp_path):
        import time

        with (tmp_path / "question_analytics.jsonl").open("a", encoding="utf-8") as handle:
            handle.write(json.dumps({
                "ts": int(time.time()), "client_hash": "legacy", "message": "historicka otazka",
                "matches_count": 3, "intent": "product_search", "session_id": "legacy-3",
                "traffic_origin": "REAL_CUSTOMER", "interaction_id": "never-recorded",
            }) + "\n")
        rows = _get("conversations", period="30d").json()["page"]["rows"]
        orphan = next(r for r in rows if r["question"] == "historicka otazka")
        assert orphan["answer"] is None
        assert orphan["products"] == []

    def test_rows_are_newest_first(self, control_center):
        rows = _get("conversations", period="30d").json()["page"]["rows"]
        timestamps = [r["ts"] for r in rows]
        assert timestamps == sorted(timestamps, reverse=True)

    def test_pagination_is_server_side(self, control_center):
        page = _get("conversations", period="30d", offset=0, limit=2).json()["page"]
        assert page["limit"] == 2
        assert page["returned"] <= 2
        assert page["total"] >= page["returned"]
        if page["total"] > 2:
            assert page["has_more"] is True
            second = _get("conversations", period="30d", offset=2, limit=2).json()["page"]
            assert second["offset"] == 2
            assert {r["interaction_id"] for r in second["rows"]} != {r["interaction_id"] for r in page["rows"]}

    def test_pagination_limit_is_capped(self, control_center):
        assert _get("conversations", period="30d", limit=100000).json()["page"]["limit"] == 200

    def test_filters_narrow_the_rows(self, control_center):
        unfiltered = _get("conversations", period="30d").json()["page"]["total"]
        faq_only = _get("conversations", period="30d", intent="faq").json()["page"]
        assert faq_only["total"] <= unfiltered
        assert all(r["intent"] == "faq" for r in faq_only["rows"])

    def test_response_status_filter_is_validated(self, control_center):
        assert _get("conversations", period="30d", response_status="maybe").status_code == 400

    def test_free_text_search_matches_the_question(self, control_center):
        page = _get("conversations", period="30d", q="kansui").json()["page"]
        assert all("kansui" in (r["question"] or "").lower() for r in page["rows"])

    def test_no_identity_or_secret_is_exposed(self, control_center):
        """Section 45: no IP, no raw client id, no token, no cookie, no
        hidden reasoning in a conversation view."""
        body = _get("conversations", period="30d").text.lower()
        for forbidden in ("\"ip\"", "client_key", "x-admin-token", "cookie",
                          "authorization", "openai_api_key", "system_prompt", "analytics_salt"):
            assert forbidden not in body, forbidden


# --------------------------------------------------------------------------
# AI Quality Center (Section 17)
# --------------------------------------------------------------------------
class TestQualityCenter:
    def test_automatic_signals_and_human_reviews_stay_separate(self, control_center):
        payload = _get("quality", period="30d").json()
        assert payload["automatic_signals"]["counts"] is not None
        assert payload["human_reviews"]["source"] == "HUMAN_REVIEW"
        assert "note" in payload["automatic_signals"]

    def test_hallucination_is_not_in_the_automatic_vocabulary(self, control_center):
        """Section 17: 'Do not label an answer as hallucinated without
        supporting evidence' - and no automatic check here can produce
        that evidence."""
        vocabulary = _get("quality", period="30d").json()["automatic_signals"]["vocabulary"]
        assert all("HALLUCINATION" not in signal for signal in vocabulary)
        assert qr.HALLUCINATION in qr.QUALITY_CLASSIFICATIONS

    def test_recording_a_review_never_changes_production(self, control_center):
        payload = _get("quality", period="30d").json()
        assert payload["production_effect"]["changes_production"] is False

    def test_accusatory_classifications_require_evidence(self, control_center):
        for classification in sorted(qr.EVIDENCE_REQUIRED):
            response = client.post(
                "/admin/intelligence/quality/reviews",
                headers=OPS_HEADERS,
                json={
                    "interaction_id": "needs-evidence", "classification": classification,
                    "severity": "HIGH", "reviewer": "auditor",
                },
            )
            assert response.status_code == 400, classification
            assert "evidence" in response.json()["detail"].lower()

    def test_an_unknown_classification_is_rejected_not_coerced(self, control_center):
        response = client.post(
            "/admin/intelligence/quality/reviews",
            headers=OPS_HEADERS,
            json={
                "interaction_id": "x", "classification": "MOSTLY_FINE",
                "severity": "HIGH", "reviewer": "auditor",
            },
        )
        assert response.status_code == 400

    def test_reviewer_identity_is_pseudonymous(self, control_center):
        response = client.post(
            "/admin/intelligence/quality/reviews",
            headers=OPS_HEADERS,
            json={
                "interaction_id": "pseudo-1", "classification": "CORRECT",
                "severity": "LOW", "reviewer": "Jana Novakova",
            },
        )
        review = response.json()["review"]
        assert "Jana" not in json.dumps(review)
        assert len(review["reviewer_id"]) == 16

    def test_reviews_are_append_only_and_the_latest_wins(self, control_center):
        for classification in ("WRONG_INTENT", "CORRECT"):
            client.post(
                "/admin/intelligence/quality/reviews",
                headers=OPS_HEADERS,
                json={
                    "interaction_id": "supersede-1", "classification": classification,
                    "severity": "LOW", "reviewer": "auditor",
                },
            )
        latest = qr.latest_by_interaction()["supersede-1"]
        assert latest["classification"] == "CORRECT"
        assert latest["history_count"] == 2
        assert len([r for r in qr.read_reviews() if r["interaction_id"] == "supersede-1"]) == 2

    def test_a_recorded_review_appears_on_the_conversation_row(self, control_center):
        rows = _get("conversations", period="30d").json()["page"]["rows"]
        target = next(r for r in rows if r["interaction_id"])
        client.post(
            "/admin/intelligence/quality/reviews",
            headers=OPS_HEADERS,
            json={
                "interaction_id": target["interaction_id"], "classification": "PARTIALLY_CORRECT",
                "severity": "MEDIUM", "reviewer": "auditor",
            },
        )
        refreshed = _get("conversations", period="30d").json()["page"]["rows"]
        updated = next(r for r in refreshed if r["interaction_id"] == target["interaction_id"])
        assert updated["quality_review"]["classification"] == "PARTIALLY_CORRECT"


# --------------------------------------------------------------------------
# Commerce / demand / FAQ / languages
# --------------------------------------------------------------------------
class TestCommerceIntelligence:
    def test_duplicate_event_delivery_does_not_inflate_metrics(self, control_center):
        """Section 48. The fixture submits the same impression event_id
        twice."""
        funnel = _get("commerce", period="30d", view="raw").json()["funnel"]
        assert funnel["counts"]["recommendation_impression"] == 1

    def test_attempts_and_confirmations_are_differentiated(self, control_center):
        counts = _get("commerce", period="30d", view="raw").json()["funnel"]["counts"]
        assert "add_to_cart_attempt" in counts and "add_to_cart_confirmed" in counts

    def test_observed_click_rate_is_named_distinctly_from_ranking_ctr(self, control_center):
        """Section 19: an operator must be able to tell the raw ratio from
        the smoothed ranking probability."""
        rows = _get("commerce", period="30d", view="raw").json()["product_engagement"]
        if rows:
            assert "observed_click_rate" in rows[0]
            assert "ctr" not in rows[0]

    def test_revenue_is_unavailable_with_a_reason(self, control_center):
        revenue = _get("commerce", period="30d").json()["revenue"]
        assert revenue["available"] is False and revenue["reason"]


class TestProductDemand:
    def test_a_genuinely_absent_product_is_classified_from_catalog_evidence(self, control_center):
        payload = _get("demand", period="30d").json()
        kansui = [r for r in payload["rows"] if "kansui" in r["example_question"].lower()]
        assert kansui, "the fixture asked for kansui, which is absent from the catalog"
        row = kansui[0]
        assert row["classification"] == "EXACT_PRODUCT_NOT_FOUND"
        assert row["catalog_evidence"]["matches"] == 0
        assert row["catalog_evidence"]["basis"] == "catalog_title_description_scan"

    def test_classification_is_never_derived_from_a_failed_search_alone(self, control_center):
        """Section 34. Every EXACT_PRODUCT_NOT_FOUND row must carry
        catalog evidence showing zero matching products - the verdict is
        structurally impossible without it."""
        for row in _get("demand", period="30d").json()["rows"]:
            if row["classification"] == "EXACT_PRODUCT_NOT_FOUND":
                assert row["catalog_evidence"]["matches"] == 0

    def test_demand_never_mutates_the_catalog(self, control_center):
        before = len(m.products)
        payload = _get("demand", period="30d").json()
        assert payload["catalog_mutation"]["performed"] is False
        assert len(m.products) == before


class TestFaqIntelligence:
    def test_support_routing_misses_are_surfaced(self, control_center):
        payload = _get("faq", period="30d", view="raw").json()
        assert "support_routing_misses" in payload
        for row in payload["support_routing_misses"]:
            assert row["routed_intent"] != "faq"
            assert row["support_topic"]

    def test_nothing_is_published_from_this_view(self, control_center):
        assert _get("faq", period="30d").json()["publication"]["performed"] is False

    def test_knowledge_base_version_is_reported(self, control_center):
        kb = _get("faq", period="30d").json()["knowledge_base"]
        assert kb["faq_records"] > 0


class TestMultilingualIntelligence:
    def test_all_seven_storefront_languages_are_listed_even_at_zero_volume(self, control_center):
        payload = _get("languages", period="30d").json()
        listed = {row["language"] for row in payload["rows"]}
        for language in ("sk", "cz", "de", "en", "pl", "hu", "vi"):
            assert language in listed, language

    def test_pre_v2_31_records_are_shown_as_unknown_not_folded_into_slovak(self, control_center, tmp_path):
        import time

        with (tmp_path / "question_analytics.jsonl").open("a", encoding="utf-8") as handle:
            handle.write(json.dumps({
                "ts": int(time.time()), "client_hash": "legacy", "message": "stara otazka",
                "matches_count": 1, "intent": "product_search", "session_id": "legacy-lang",
                "traffic_origin": "REAL_CUSTOMER",
            }) + "\n")
        rows = {r["language"]: r for r in _get("languages", period="30d").json()["rows"]}
        assert rows["unknown"]["questions"] >= 1
        assert rows["unknown"]["instrumented"] is False

    def test_no_customer_message_is_translated(self, control_center):
        assert _get("languages", period="30d").json()["translation"]["performed"] is False


class TestReleaseMonitoring:
    def test_no_causal_claim_is_made(self, control_center):
        assert _get("releases", period="30d").json()["causality"]["asserted"] is False

    def test_insufficient_samples_are_flagged(self, control_center):
        for row in _get("releases", period="30d").json()["by_version"]:
            assert "sufficient_sample" in row
            if row["questions"] < 50:
                assert row["sufficient_sample"] is False

    def test_unversioned_history_is_labelled(self, control_center, tmp_path):
        import time

        with (tmp_path / "question_analytics.jsonl").open("a", encoding="utf-8") as handle:
            handle.write(json.dumps({
                "ts": int(time.time()), "client_hash": "legacy", "message": "stara otazka",
                "matches_count": 1, "intent": "product_search", "session_id": "legacy-ver",
                "traffic_origin": "REAL_CUSTOMER",
            }) + "\n")
        versions = {r["app_version"] for r in _get("releases", period="30d").json()["by_version"]}
        assert "pre_v2_31_unversioned" in versions


class TestAlerts:
    def test_every_alert_carries_evidence_and_a_sample_size(self, control_center):
        for alert in _get("alerts", period="30d").json()["alerts"]:
            assert alert["evidence"]
            assert "sample_size" in alert
            assert alert["recommended_investigation"]
            assert alert["customer_impact"]

    def test_thresholds_are_disclosed(self, control_center):
        thresholds = _get("alerts", period="30d").json()["thresholds"]
        assert thresholds["no_result_rate"] > 0
        assert thresholds["no_result_min_questions"] >= 1

    def test_external_notifications_are_not_activated(self, control_center):
        assert _get("alerts", period="30d").json()["external_notifications"]["enabled"] is False

    def test_low_volume_does_not_raise_a_rate_alert(self, control_center):
        """Section 41: no alert may fire on a handful of questions. The
        fixture has ~5, far below NO_RESULT_MIN_QUESTIONS."""
        codes = {a["code"] for a in _get("alerts", period="30d").json()["alerts"]}
        assert "NO_RESULT_RATE_HIGH" not in codes


class TestSystemHealth:
    def test_system_reports_streams_and_timezone_source(self, control_center):
        payload = _get("system").json()
        assert "questions" in payload["streams"]
        assert payload["display_timezone"] == "Europe/Bratislava"
        assert payload["display_timezone_source"] in ("zoneinfo", "builtin_eu_rule")

    def test_system_exposes_no_filesystem_path_or_secret(self, control_center):
        body = _get("system").text
        assert "/tmp" not in body and "C:\\\\" not in body
        assert "analytics_salt" not in body.lower()


# --------------------------------------------------------------------------
# Exports (Section 20 / 45)
# --------------------------------------------------------------------------
class TestExports:
    @pytest.mark.parametrize("report", sorted(export_mod.REPORT_COLUMNS))
    def test_every_report_exports_as_csv(self, control_center, report):
        response = client.get(
            "/admin/intelligence/export",
            headers=READ_HEADERS,
            params={"report": report, "export_format": "csv", "period": "30d"},
        )
        assert response.status_code == 200
        assert response.headers["content-type"].startswith("text/csv")
        header = response.text.splitlines()[0]
        assert header == ",".join(export_mod.REPORT_COLUMNS[report])

    @pytest.mark.parametrize("report", sorted(export_mod.REPORT_COLUMNS))
    def test_every_report_exports_as_json(self, control_center, report):
        response = client.get(
            "/admin/intelligence/export",
            headers=READ_HEADERS,
            params={"report": report, "export_format": "json", "period": "30d"},
        )
        assert response.status_code == 200
        payload = response.json()
        assert payload["columns"] == list(export_mod.REPORT_COLUMNS[report])
        assert payload["window"]["period"] == "30d"

    def test_csv_neutralises_spreadsheet_formula_injection(self, control_center):
        """A customer question is attacker-controlled text that lands in a
        cell. Without the quote prefix, opening the export in Excel would
        execute it."""
        client.post(
            "/chat",
            json={"message": "=cmd|'/c calc'!A1 mate ryzu", "session_id": "v231b-inject", "limit": 3},
        )
        text = client.get(
            "/admin/intelligence/export",
            headers=READ_HEADERS,
            params={"report": "conversations", "export_format": "csv", "period": "30d"},
        ).text
        rows = [line for line in text.splitlines() if "cmd|" in line]
        assert rows, "the injected question should be in the export"
        assert "'=cmd|" in rows[0]
        assert ",=cmd|" not in rows[0]

    @pytest.mark.parametrize("payload", ["=1+1", "+1", "-1", "@SUM(A1)", "\tTAB", "\rCR"])
    def test_every_dangerous_prefix_is_escaped(self, payload):
        assert export_mod.sanitize_cell(payload).startswith("'")

    def test_safe_values_are_not_mangled(self):
        assert export_mod.sanitize_cell("ryza jasminova") == "ryza jasminova"
        assert export_mod.sanitize_cell(12) == "12"
        assert export_mod.sanitize_cell(None) == ""
        assert export_mod.sanitize_cell(True) == "true"

    def test_json_export_is_not_quote_prefixed(self):
        """JSON is not formula-interpreted; prefixing would corrupt a
        machine consumer's data to defend against a risk it does not have."""
        rows, _ = export_mod.to_json([{"question": "=1+1"}], ("question",))
        assert rows[0]["question"] == "=1+1"

    def test_restricted_fields_can_never_be_exported(self):
        for forbidden in ("ip", "client_key", "openai_api_key", "system_prompt", "cookie"):
            with pytest.raises(export_mod.ExportError):
                export_mod.to_csv([{forbidden: "x"}], (forbidden,))

    def test_an_unknown_report_is_rejected(self, control_center):
        assert client.get(
            "/admin/intelligence/export",
            headers=READ_HEADERS,
            params={"report": "everything", "export_format": "csv"},
        ).status_code == 400

    def test_xlsx_is_declared_unavailable_rather_than_faked(self, control_center):
        response = client.get(
            "/admin/intelligence/export",
            headers=READ_HEADERS,
            params={"report": "intents", "export_format": "xlsx"},
        )
        assert response.status_code == 400
        assert "xlsx" in response.json()["detail"].lower()
        assert export_mod.xlsx_availability()["available"] is False

    def test_exports_reconcile_with_the_dashboard(self, control_center):
        """Section 20: 'Exports must reconcile with dashboard filters and
        totals.' Same filters in, same row count out."""
        dashboard = _get("conversations", period="30d", view="raw", limit=200).json()["page"]
        exported = client.get(
            "/admin/intelligence/export",
            headers=READ_HEADERS,
            params={"report": "conversations", "export_format": "json", "period": "30d",
                    "view": "raw", "limit": 200},
        ).json()
        assert exported["row_count"] == dashboard["total"]

    def test_export_respects_the_intent_filter(self, control_center):
        exported = client.get(
            "/admin/intelligence/export",
            headers=READ_HEADERS,
            params={"report": "conversations", "export_format": "json", "period": "30d",
                    "intent": "faq", "view": "raw"},
        ).json()
        assert all(row["intent"] == "faq" for row in exported["rows"])

    def test_export_row_limit_is_bounded(self, control_center):
        response = client.get(
            "/admin/intelligence/export",
            headers=READ_HEADERS,
            params={"report": "conversations", "export_format": "json", "period": "30d", "limit": 10**9},
        )
        assert response.status_code == 200
        assert response.json()["row_count"] <= export_mod.MAX_EXPORT_ROWS


class TestExistingToolsArePreserved:
    """Section 12: 'Do not remove existing features merely because the
    interface is being upgraded.'"""

    @pytest.mark.parametrize(
        "path",
        [
            "/admin/analytics/summary",
            "/admin/analytics/top-questions",
            "/admin/analytics/no-results",
            "/admin/analytics/intents",
            "/admin/analytics/tasks",
            "/admin/analytics/events-summary",
            "/admin/analytics/behavioral-rankings",
            "/admin/analytics/fbt-pairs",
            "/admin/audit/status",
            "/admin/audit/conversations",
            "/admin/qa/status",
            "/admin/learning/status",
            "/admin/search-quality/status",
        ],
    )
    def test_pre_existing_admin_endpoint_still_responds(self, control_center, path):
        assert client.get(path, headers=READ_HEADERS).status_code == 200

    def test_both_dashboards_are_served(self, control_center):
        for page in ("/static/admin_dashboard.html", "/static/admin_control_center.html"):
            response = client.get(page)
            assert response.status_code == 200
            assert "text/html" in response.headers["content-type"]


class TestDashboardSources:
    """Static source assertions over the two dashboard HTML files.

    Static rather than DOM-executed for the same reason
    `tests/js/widget.test.mjs` documents: Node is not available on the
    machine that authors these files, so the authoritative frontend oracle
    is CI. These checks pin the things that would silently rot - the
    ROOT-01 cache fix, the presence of every required section, and the
    escaping discipline."""

    @pytest.fixture
    def control_center_html(self) -> str:
        return _read_dashboard("admin_control_center.html")

    @pytest.fixture
    def legacy_html(self) -> str:
        return _read_dashboard("admin_dashboard.html")

    def test_legacy_dashboard_invalidates_every_panel_on_a_period_change(self, legacy_html):
        """ROOT-01. The old handler reloaded only the VISIBLE panel, so
        every other tab kept serving data from the previous period."""
        assert "invalidateAllPanelsAndReload" in legacy_html
        assert 'getElementById("daysSelect").addEventListener("change", invalidateAllPanelsAndReload)' in legacy_html
        assert 'addEventListener("change", reloadActivePanel)' not in legacy_html

    def test_legacy_dashboard_keeps_all_of_its_original_panels(self, legacy_html):
        """Section 12: an interface upgrade must not remove features."""
        for panel in ("overview", "questions", "noresults", "intents", "events",
                      "behavioral", "fbt", "embeddings"):
            assert f'data-panel="{panel}"' in legacy_html, panel

    def test_legacy_dashboard_links_to_the_control_center(self, legacy_html):
        assert "admin_control_center.html" in legacy_html

    def test_control_center_invalidates_every_section_on_a_filter_change(self, control_center_html):
        assert "function applyFilters()" in control_center_html
        assert "loaded.clear();" in control_center_html

    def test_control_center_guards_against_out_of_order_responses(self, control_center_html):
        """Async request ordering was one of the ROOT-01 suspects named in
        the brief; a stale response must never overwrite a newer one."""
        assert "requestSeq" in control_center_html
        assert "if (seq !== requestSeq) return;" in control_center_html

    @pytest.mark.parametrize(
        "section",
        ["overview", "conversations", "quality", "commerce", "demand", "recipes",
         "faq", "languages", "behavioral", "releases", "alerts", "exports",
         "system", "tools"],
    )
    def test_every_required_section_exists(self, control_center_html, section):
        """Section 13 names fourteen navigation sections."""
        assert f'data-section="{section}"' in control_center_html
        assert f'id="s-{section}"' in control_center_html

    def test_every_global_filter_exists(self, control_center_html):
        """Section 14."""
        for field in ("fPeriod", "fStart", "fEnd", "fView", "fLanguage",
                      "fIntent", "fStatus", "fQuery"):
            assert f'id="{field}"' in control_center_html, field
        for period in ("24h", "7d", "14d", "30d", "60d", "90d", "all", "custom"):
            assert f'value="{period}"' in control_center_html, period

    def test_the_interface_declares_loading_empty_and_error_states(self, control_center_html):
        for marker in ('class="loading"', 'class="empty"', 'class="notice bad"',
                       'class="spinner"', 'class="badge muted"'):
            assert marker in control_center_html, marker

    def test_unavailable_renders_as_text_not_zero(self, control_center_html):
        assert "nedostupné" in control_center_html

    def test_the_interface_is_responsive(self, control_center_html):
        assert "@media (max-width: 900px)" in control_center_html
        assert 'class="table-wrap"' in control_center_html

    def test_server_data_is_escaped_before_rendering(self, control_center_html):
        """Every server-supplied string reaching the DOM goes through
        esc(). Spot-checked on the paths that render the most
        attacker-influenced text: the question, the answer, and the error
        banner."""
        assert "function esc(value)" in control_center_html
        assert "esc(message)" in control_center_html           # error banner
        assert "esc(row.question)" in control_center_html or "esc(r._row.question)" in control_center_html
        assert "esc(row.answer)" in control_center_html or "esc(r._row.answer)" in control_center_html
        # The raw, unescaped forms must never appear.
        for raw in ("+ message +", "+ row.question +", "+ row.answer +"):
            assert raw not in control_center_html, raw

    def test_no_external_resource_is_loaded(self, control_center_html):
        """No CDN is reachable from this service, and a dashboard that
        silently fails to load a chart library is worse than one that has
        none."""
        for forbidden in ("cdn.", "https://unpkg", "googleapis", "<script src="):
            assert forbidden not in control_center_html, forbidden

    def test_the_admin_token_is_never_put_in_a_url(self, control_center_html):
        assert "x-admin-token" in control_center_html  # sent as a header
        assert "token=" not in control_center_html

    def test_the_control_center_states_what_it_cannot_measure(self, control_center_html):
        """The honesty rules must be visible to the operator, not only
        enforced in the API."""
        assert "Overené nákupy" in control_center_html
        assert "bez menovateľa" in control_center_html
