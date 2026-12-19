"""
tests/test_support_routing_v2_31c.py  -  V2.31c regression net for
customer-support intent routing (ROOT-08).

Every case in TestObservedProductionQuestions is a VERBATIM question from
the December 2026 production audit, with the routing it produced at
baseline recorded in the docstring. These are the regression candidates
Section 42 asks for, promoted into locked tests.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("RATE_LIMIT_PER_MINUTE", "100000")

import app.main as m
from app import support_routing as sr


class _FakeRequest:
    class client:
        host = "127.0.0.1"

    headers: dict = {}


def _chat(message: str, session_id: str, limit: int = 8) -> dict:
    return m.chat(m.ChatRequest(message=message, session_id=session_id, limit=limit), _FakeRequest())


# --------------------------------------------------------------------------
# Topic detection
# --------------------------------------------------------------------------
class TestTopicDetection:
    @pytest.mark.parametrize(
        "message,topic",
        [
            ("Potrebujem stornovat objednavku", sr.TOPIC_ORDER_CANCELLATION),
            ("Storno objednavky", sr.TOPIC_ORDER_CANCELLATION),
            ("Chcem zrusit objednavku", sr.TOPIC_ORDER_CANCELLATION),
            ("Bestellung stornieren", sr.TOPIC_ORDER_CANCELLATION),
            ("preco moj ucet blokovany", sr.TOPIC_ACCOUNT_BLOCKED),
            ("Mam zablokovany ucet", sr.TOPIC_ACCOUNT_BLOCKED),
            ("Zlavovy kod", sr.TOPIC_DISCOUNT_CODE),
            ("Kde zadam zlavovy kupon?", sr.TOPIC_DISCOUNT_CODE),
            ("Do you have a discount code?", sr.TOPIC_DISCOUNT_CODE),
            ("dostanem lepsiu cenu na ico?", sr.TOPIC_B2B_PRICING),
            ("Mozem nakupovat na firmu?", sr.TOPIC_B2B_PRICING),
            ("chcem objednat na dobierku", sr.TOPIC_PAYMENT_METHODS),
            ("Kde je moja objednavka?", sr.TOPIC_ORDER_TRACKING),
            ("Neviem sa prihlasit", sr.TOPIC_ACCOUNT_ACCESS),
            ("Zabudol som heslo", sr.TOPIC_ACCOUNT_ACCESS),
            ("Neprisiel mi overovaci email", sr.TOPIC_REGISTRATION),
            ("Chcem reklamovat poskodeny produkt", sr.TOPIC_COMPLAINT),
            ("Potrebujem fakturu", sr.TOPIC_INVOICE),
            ("Chcem hovorit s clovekom", sr.TOPIC_HUMAN_SUPPORT),
        ],
    )
    def test_support_topics_are_recognised(self, message, topic):
        assert sr.support_topic(message) == topic

    @pytest.mark.parametrize(
        "message",
        [
            "mate ryzu",
            "Ake suroviny na sushi predavate?",
            "Chcem robit Pad Thai pre 6. Co potrebujem?",
            "Co este potrebujem?",
            "Mate kansui?",
            "Hot pot",
            "Teriyaki omacka bezlepkova LEE KUM KEE 368 g",
            "Ktore rezance su vhodne na bumbo nambo",
        ],
    )
    def test_product_and_recipe_questions_are_not_support(self, message):
        """The mirror-image failure: a support detector that also catches
        product questions is worse than the bug it fixes."""
        assert sr.support_topic(message) is None

    def test_accents_and_misspellings_are_tolerated(self):
        for variant in (
            "Potrebujem stornovať objednávku",
            "potrebujem stornovat objednavku",
            "POTREBUJEM STORNOVAT OBJEDNAVKU",
            "Potrebujem  stornovat   objednavku !!",
        ):
            assert sr.support_topic(variant) == sr.TOPIC_ORDER_CANCELLATION


class TestMixedIntentIsPreserved:
    """Section 21: 'Preserve legitimate mixed-intent questions.' These are
    the exact cases that caught the first version of this fix - the full
    suite failed on both and they are locked here as well as in their
    original test files."""

    def test_bulk_company_product_request_is_not_support(self):
        assert sr.support_topic("Chcem nakupovat ryzu na firmu, kolko kusov odporucate?") is None

    def test_pack_size_recommendation_is_not_support(self):
        assert sr.support_topic(
            "Potrebujem sriracha omacku na 20 porcii, ake velke balenie mi odporucate?"
        ) is None

    def test_a_greeting_with_a_question_is_not_a_greeting(self):
        assert sr.is_greeting_only("ahoj, mate ryzu?") is False
        assert sr.support_topic("ahoj, mate ryzu?") is None

    def test_a_bare_greeting_is_a_greeting(self):
        for greeting in ("ahoj", "Dobry den", "Hello", "Dobry den prajem"):
            assert sr.is_greeting_only(greeting) is True

    def test_greetings_never_widen_the_faq_gate(self):
        """A greeting is reported as a topic for analytics, but
        data/knowledge.json has no greeting record, so sending it to FAQ
        retrieval would only add a failed lookup."""
        assert sr.support_topic("ahoj") == sr.TOPIC_GREETING
        assert sr.is_support_query("ahoj") is False

    def test_hard_topics_are_not_guarded_by_a_product_request(self):
        """A cancellation is a cancellation even if the sentence also asks
        for a recommendation."""
        assert sr.support_topic(
            "Chcem stornovat objednavku, a co mi odporucate namiesto toho?"
        ) == sr.TOPIC_ORDER_CANCELLATION


class TestMarkerBlastRadius:
    """Every support marker must be absent from the product catalog. A
    marker that matches product text would route genuine product searches
    into support - the mirror image of ROOT-08. This is the same
    blast-radius discipline every existing FAQ marker in app/main.py was
    added under, enforced automatically rather than by hand."""

    def test_no_phrase_marker_appears_in_any_product(self):
        from app.search import normalize

        haystacks = [
            f"{normalize(p.title or '')} {normalize(getattr(p, 'description', '') or '')}"
            for p in m.products
        ]
        offenders = []
        for topic, markers in sr._PHRASE_MARKERS.items():
            for marker in markers:
                hits = sum(1 for h in haystacks if marker in h)
                if hits:
                    offenders.append((topic, marker, hits))
        assert offenders == [], f"support markers collide with catalog text: {offenders}"

    def test_no_word_marker_appears_as_a_word_in_any_product(self):
        import re

        from app.search import normalize

        haystacks = [
            f" {normalize(p.title or '')} {normalize(getattr(p, 'description', '') or '')} "
            for p in m.products
        ]
        offenders = []
        for topic, markers in sr._WORD_MARKERS.items():
            for marker in markers:
                pattern = re.compile(rf"(?<![a-z0-9]){re.escape(marker)}(?![a-z0-9])")
                hits = sum(1 for h in haystacks if pattern.search(h))
                if hits:
                    offenders.append((topic, marker, hits))
        assert offenders == [], f"support word markers collide with catalog text: {offenders}"


class TestEscalationAnswers:
    def test_escalation_only_for_topics_needing_a_human(self):
        assert sr.escalation_answer(sr.TOPIC_ORDER_CANCELLATION, "sk")
        assert sr.escalation_answer(sr.TOPIC_ACCOUNT_BLOCKED, "sk")
        assert sr.escalation_answer(sr.TOPIC_DISCOUNT_CODE, "sk") is None
        assert sr.escalation_answer(sr.TOPIC_B2B_PRICING, "sk") is None
        assert sr.escalation_answer(None, "sk") is None

    @pytest.mark.parametrize("language", ["sk", "cz", "de", "en", "pl", "hu", "vi"])
    def test_every_storefront_language_has_an_escalation(self, language):
        answer = sr.escalation_answer(sr.TOPIC_ORDER_CANCELLATION, language)
        assert answer and len(answer) > 40

    def test_unknown_language_falls_back_to_slovak(self):
        assert sr.escalation_answer(sr.TOPIC_ORDER_CANCELLATION, "xx") == sr.escalation_answer(
            sr.TOPIC_ORDER_CANCELLATION, "sk"
        )

    def test_escalation_uses_the_verified_support_channel_only(self):
        """Section 22: never invent business information. The only contact
        that may appear is the one already grounded elsewhere in this
        codebase (missing_composition_answer / invoice_support_answer)."""
        for language in ("sk", "cz", "de", "en", "pl", "hu", "vi"):
            for topic in sr.TOPICS_REQUIRING_HUMAN_AGENT:
                answer = sr.escalation_answer(topic, language) or ""
                assert "info@foodland.sk" not in answer
                if "@" in answer:
                    assert "eshop@foodland.sk" in answer

    def test_escalation_never_invents_a_deadline_fee_or_code(self):
        import re

        for language in ("sk", "cz", "de", "en", "pl", "hu", "vi"):
            for topic in sr.TOPICS_REQUIRING_HUMAN_AGENT:
                answer = (sr.escalation_answer(topic, language) or "").lower()
                # No currency amount, no percentage, no "within N hours/days".
                assert not re.search(r"\d+\s*(eur|€|%)", answer), (topic, language)
                assert not re.search(r"\b\d+\s*(hod|hour|dni|day|tag|godzin|ora|gio)", answer), (topic, language)

    def test_escalation_does_not_claim_to_inspect_the_order(self):
        answer = sr.escalation_answer(sr.TOPIC_ORDER_CANCELLATION, "en").lower()
        assert "cannot see" in answer or "cannot" in answer


# --------------------------------------------------------------------------
# End-to-end: the questions as the customers actually typed them
# --------------------------------------------------------------------------
class TestObservedProductionQuestions:
    """Verbatim questions from the December 2026 production audit. The
    `baseline` note on each test records what this exact code produced
    BEFORE V2.31c, measured by direct probe."""

    def test_order_cancellation_is_not_answered_with_products(self):
        """Baseline: intent=product_search, 0 products, answer was
        'Nenasla som presny produkt...'."""
        r = _chat("Potrebujem stornovat objednavku", "v231c-storno-1")
        assert r.get("intent") == "faq"
        assert r.get("support_topic") == sr.TOPIC_ORDER_CANCELLATION
        assert r.get("support_escalation") is True
        assert len(r.get("products") or []) == 0
        assert "eshop@foodland.sk" in r["answer"]

    def test_short_cancellation_phrasing_routes_identically(self):
        """Baseline: intent=product_search, 0 products."""
        r = _chat("Storno objednavky", "v231c-storno-2")
        assert r.get("intent") == "faq"
        assert r.get("support_topic") == sr.TOPIC_ORDER_CANCELLATION

    def test_blocked_account_is_not_answered_with_the_registration_faq(self):
        """Baseline: intent=product_search, 0 products. An intermediate
        version of this fix was WORSE - it confidently returned 'Nie,
        registracia nie je povinna' (the registration FAQ) because the
        retrieval scored on the shared token 'ucet'. The knowledge base
        has zero blocked-account records, so any retrieved answer here is
        wrong by construction."""
        r = _chat("preco moj ucet blokovany", "v231c-blocked-1")
        assert r.get("intent") == "faq"
        assert r.get("support_topic") == sr.TOPIC_ACCOUNT_BLOCKED
        assert r.get("support_escalation") is True
        assert "registrácia nie je povinná" not in r["answer"]
        assert "eshop@foodland.sk" in r["answer"]

    def test_discount_code_returns_the_coupon_faq_not_iced_tea(self):
        """Baseline: intent=product_search with 5 products, all iced teas.
        'Kde zadam zlavovy kupon?' exists in data/knowledge.json."""
        r = _chat("Zlavovy kod", "v231c-discount-1")
        assert r.get("intent") == "faq"
        assert len(r.get("products") or []) == 0
        assert "koší" in r["answer"].lower() or "kupón" in r["answer"].lower()

    def test_b2b_price_question_returns_the_company_faq_not_menu_boxes(self):
        """Baseline: intent=product_search with 5 products, all plastic
        menu boxes. 'Mozem nakupovat na firmu?' exists in the knowledge
        base."""
        r = _chat("dostanem lepsiu cenu na ico?", "v231c-b2b-1")
        assert r.get("intent") == "faq"
        assert len(r.get("products") or []) == 0
        assert "IČO" in r["answer"] or "ičo" in r["answer"].lower()

    def test_cash_on_delivery_reaches_the_payment_faq(self):
        """Baseline: intent=product_search. FAQ_INTENT_MARKERS had no
        'dobierk' entry, so this never reached the COD shortcut that
        best_direct_faq_answer() already had."""
        r = _chat("chcem objednat na dobierku", "v231c-cod-1")
        assert r.get("intent") == "faq"
        assert "dobierk" in r["answer"].lower()

    def test_free_shipping_variant_returns_the_threshold_not_the_courier_list(self):
        """Baseline: 'doprava zadarmo' correctly quoted the 49 EUR
        threshold, but the near-identical 'Kedy je doprava zdarma' fell
        through to the delivery-METHODS answer. Same record, same intent,
        one word of variation - 25 vs 5 occurrences in the audit."""
        zadarmo = _chat("doprava zadarmo", "v231c-ship-1")
        zdarma = _chat("Kedy je doprava zdarma", "v231c-ship-2")
        assert zadarmo.get("intent") == "faq" and zdarma.get("intent") == "faq"
        assert "49" in zadarmo["answer"]
        assert "49" in zdarma["answer"], "the 'zdarma' spelling must reach the same record"

    def test_store_location_still_answers_with_the_address(self):
        """Baseline: already correct - locked so this fix cannot regress it."""
        r = _chat("Kde sa nachadza kamenna predajna?", "v231c-store-1")
        assert r.get("intent") == "faq"
        assert "Vajnorsk" in r["answer"]


class TestSupportRoutingDoesNotBreakShopping:
    """A support fix that costs product recall is not a fix. These assert
    the commercially important paths still behave."""

    def test_plain_product_search_still_returns_products(self):
        r = _chat("mate ryzu", "v231c-shop-1")
        assert len(r.get("products") or []) > 0

    def test_recipe_shopping_still_returns_a_shopping_list(self):
        r = _chat("Chcem robit Pad Thai pre 6. Co potrebujem?", "v231c-shop-2")
        assert r.get("intent") == "recipe_to_products"
        assert len(r.get("products") or []) > 0

    def test_support_escalation_never_fires_for_a_product_question(self):
        for message in ("mate ryzu", "Hot pot", "Edamame", "Ake suroviny na sushi predavate?"):
            r = _chat(message, f"v231c-noesc-{abs(hash(message))}")
            assert r.get("support_escalation") is not True, message


class TestSupportRoutingIsObservable:
    """The Control Center's FAQ section reads these, so they must be the
    same question the routing cascade asks."""

    def test_main_exposes_the_same_predicates(self):
        assert m.is_support_intent_query("Potrebujem stornovat objednavku") is True
        assert m.is_support_intent_query("mate ryzu") is False
        assert m.support_intent_topic("Zlavovy kod") == sr.TOPIC_DISCOUNT_CODE

    def test_faq_gate_is_widened_not_duplicated(self):
        """is_faq_intent() must now return True for the support questions
        that previously fell straight through to product search."""
        for message in ("Zlavovy kod", "dostanem lepsiu cenu na ico?", "preco moj ucet blokovany"):
            assert m.is_faq_intent(message) is True, message
