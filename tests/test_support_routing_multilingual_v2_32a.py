"""
tests/test_support_routing_multilingual_v2_32a.py  -  V2.32a regression
net for multilingual customer-support intent routing.

WHAT V2.32a FIXED. V2.31c shipped support-topic routing with markers for
Slovak, English and German. Foodland operates seven storefronts, and a
probe of the other four measured eight support questions falling straight
through to product search - a Polish customer asking to cancel an order
got five unrelated products.

Measured BEFORE this sprint (local probe, no production traffic):

    CZ  "Kde zadam slevovy kod?"               -> product_search, 5 products
    PL  "Chce anulowac zamowienie"             -> product_search, 5 products
    PL  "Gdzie wpisac kod rabatowy?"           -> product_search, 5 products
    HU  "Szeretnem lemondani a rendelest"      -> product_search
    HU  "Miert van zarolva a fiokom?"          -> product_search
    HU  "Hol adhatom meg a kedvezmeny kodot?"  -> product_search
    VI  "Tai sao tai khoan cua toi bi khoa?"   -> product_search, 5 products
    VI  "Nhap ma giam gia o dau?"              -> product_search, 5 products

Separately, `detect_query_language()` returned "sk" for every English
support question, because `EN_LANGUAGE_MARKERS` had been tuned for
product/recipe/allergen vocabulary. V2.31c's English escalation text
therefore existed but was unreachable - an English customer asking to
cancel an order received Slovak.
"""
from __future__ import annotations

import glob
import json
import os
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("RATE_LIMIT_PER_MINUTE", "100000")

import app.main as m
from app import support_routing as sr
from app.search import normalize, raw_tokens


class _FakeRequest:
    class client:
        host = "127.0.0.1"

    headers: dict = {}


def _chat(message: str, session_id: str, limit: int = 5) -> dict:
    return m.chat(m.ChatRequest(message=message, session_id=session_id, limit=limit), _FakeRequest())


#: Every marker V2.32a added. Kept explicit so the safety tests below
#: check exactly the new surface rather than re-checking V2.31c's.
NEW_MARKERS: tuple[str, ...] = (
    "anulowac", "anulowanie zamowienia", "zrezygnowac z zamowien",
    "lemondani", "lemondom", "visszamondani", "rendelest lemond",
    "zarolva", "zarolt", "letiltva", "letiltott", "bi khoa", "khoa tai khoan",
    "slevovy kod", "slevovy kupon", "kod rabatowy", "kupon rabatowy",
    "kedvezmeny kod", "kedvezmenykod", "ma giam gia", "ma khuyen mai",
)

NEW_EN_MARKERS: tuple[str, ...] = (
    "cancel", "order", "account", "password", "refund", "invoice",
    "blocked", "need", "where", "email", "login", "register", "payment",
    "discount", "code", "complaint", "support", "help", "track",
)


@pytest.fixture(scope="module")
def corpus() -> list[str]:
    """The project's own customer-question corpora (11 627 questions)."""
    questions: list[str] = []
    for path in glob.glob(str(ROOT / "tests" / "*.jsonl")):
        with open(path, encoding="utf-8") as handle:
            for line in handle:
                try:
                    record = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if not isinstance(record, dict):
                    continue
                for key in ("query", "question", "message", "text", "utterance", "input"):
                    if isinstance(record.get(key), str):
                        questions.append(record[key])
                        break
    return questions


# --------------------------------------------------------------------------
# The eight measured failures
# --------------------------------------------------------------------------
class TestMeasuredMultilingualFailures:
    @pytest.mark.parametrize(
        "language,message,topic",
        [
            ("CZ", "Kde zadam slevovy kod?", sr.TOPIC_DISCOUNT_CODE),
            ("PL", "Chce anulowac zamowienie", sr.TOPIC_ORDER_CANCELLATION),
            ("PL", "Gdzie wpisac kod rabatowy?", sr.TOPIC_DISCOUNT_CODE),
            ("HU", "Szeretnem lemondani a rendelest", sr.TOPIC_ORDER_CANCELLATION),
            ("HU", "Miert van zarolva a fiokom?", sr.TOPIC_ACCOUNT_BLOCKED),
            ("HU", "Hol adhatom meg a kedvezmeny kodot?", sr.TOPIC_DISCOUNT_CODE),
            ("VI", "Tai sao tai khoan cua toi bi khoa?", sr.TOPIC_ACCOUNT_BLOCKED),
            ("VI", "Nhap ma giam gia o dau?", sr.TOPIC_DISCOUNT_CODE),
        ],
    )
    def test_topic_is_detected(self, language, message, topic):
        assert sr.support_topic(message) == topic, language

    @pytest.mark.parametrize(
        "language,message",
        [
            ("CZ", "Kde zadam slevovy kod?"),
            ("PL", "Chce anulowac zamowienie"),
            ("PL", "Gdzie wpisac kod rabatowy?"),
            ("HU", "Szeretnem lemondani a rendelest"),
            ("HU", "Miert van zarolva a fiokom?"),
            ("HU", "Hol adhatom meg a kedvezmeny kodot?"),
            ("VI", "Tai sao tai khoan cua toi bi khoa?"),
            ("VI", "Nhap ma giam gia o dau?"),
        ],
    )
    def test_no_longer_answered_with_products(self, language, message):
        """The whole point: these used to return up to five unrelated
        products. A support question must not be answered with a product
        list."""
        result = _chat(message, f"v232a-{language}-{abs(hash(message))}")
        assert result.get("intent") == "faq", (language, result.get("intent"))
        assert len(result.get("products") or []) == 0, language

    def test_slovak_and_english_and_german_still_route(self):
        """V2.31c's coverage must not regress while extending it."""
        for message, topic in (
            ("Potrebujem stornovat objednavku", sr.TOPIC_ORDER_CANCELLATION),
            ("I need to cancel my order", sr.TOPIC_ORDER_CANCELLATION),
            ("Ich moechte meine Bestellung stornieren", sr.TOPIC_ORDER_CANCELLATION),
            ("preco moj ucet blokovany", sr.TOPIC_ACCOUNT_BLOCKED),
            ("Why is my account blocked?", sr.TOPIC_ACCOUNT_BLOCKED),
            ("Zlavovy kod", sr.TOPIC_DISCOUNT_CODE),
            ("Where do I enter a discount code?", sr.TOPIC_DISCOUNT_CODE),
            ("Wo gebe ich den Rabattcode ein?", sr.TOPIC_DISCOUNT_CODE),
        ):
            assert sr.support_topic(message) == topic, message


# --------------------------------------------------------------------------
# Safety: the new markers must not hijack anything
# --------------------------------------------------------------------------
class TestNewMarkerSafety:
    def test_no_new_marker_appears_in_the_catalog(self):
        """A marker that matches product text would route genuine product
        searches into support - the mirror image of the defect being
        fixed. This is the same automated blast-radius check V2.31c
        introduced, applied to the new surface."""
        haystacks = [
            f"{normalize(p.title or '')} {normalize(getattr(p, 'description', '') or '')}"
            for p in m.products
        ]
        offenders = [(mk, sum(1 for h in haystacks if mk in h)) for mk in NEW_MARKERS]
        offenders = [(mk, n) for mk, n in offenders if n]
        assert offenders == [], f"new support markers collide with catalog text: {offenders}"

    def test_no_new_marker_captures_an_existing_corpus_question(self, corpus):
        """The new markers target languages this Slovak corpus does not
        contain, so capturing ANY corpus question would be a false
        positive."""
        captured = []
        for question in corpus:
            haystack = " " + " ".join(normalize(question).split()) + " "
            for marker in NEW_MARKERS:
                if marker in haystack:
                    captured.append((marker, question[:70]))
                    break
        assert captured == [], f"new markers captured corpus questions: {captured[:5]}"

    def test_support_routing_volume_is_unchanged_on_the_slovak_corpus(self, corpus):
        """221 occurrences across 220 distinct questions, identical to
        V2.31c - one question appears twice in the corpus."""
        routed = [q for q in corpus if sr.support_topic(q)]
        assert len(routed) == 221
        assert len(set(routed)) == 220

    def test_product_questions_are_still_product_questions(self):
        for message in (
            "mate ryzu",
            "Ake suroviny na sushi predavate?",
            "Chcem robit Pad Thai pre 6. Co potrebujem?",
            "wasabi pasta",
            "Hot pot",
            "Chcem nakupovat ryzu na firmu, kolko kusov odporucate?",
        ):
            assert sr.support_topic(message) is None, message

    def test_out_of_domain_stock_market_questions_are_not_promotions(self, corpus):
        """Slovak "akcie" means BOTH promotions AND stock shares. The
        corpus contains 39 deliberate out-of-domain questions of the form
        "ake akcie kupit na burze". V2.32a deliberately did NOT add a
        promotions topic for that reason - this locks the decision."""
        stock = [q for q in corpus if "burz" in normalize(q)]
        assert len(stock) >= 30, "expected the out-of-domain stock questions to still exist"
        for question in stock:
            assert sr.support_topic(question) is None, question


# --------------------------------------------------------------------------
# English language detection for support questions
# --------------------------------------------------------------------------
class TestEnglishSupportLanguageDetection:
    @pytest.mark.parametrize(
        "message",
        [
            "I need to cancel my order",
            "Why is my account blocked?",
            "Where do I enter a discount code?",
            "How do I track my order?",
            "I forgot my password, where do I reset it?",
        ],
    )
    def test_english_support_questions_are_detected_as_english(self, message):
        """Before V2.32a these returned "sk", so an English customer
        received the Slovak escalation even though English text existed."""
        assert m.detect_query_language(message) == "en", message

    def test_english_customer_receives_the_english_escalation(self):
        result = _chat("I need to cancel my order", "v232a-en-escalation")
        assert result.get("support_escalation") is True
        answer = result["answer"]
        assert "customer support" in answer.lower() or "cannot see" in answer.lower()
        assert "eshop@foodland.sk" in answer
        # Must not be the Slovak text.
        assert "zrušením" not in answer and "Napíšte" not in answer

    def test_slovak_customer_still_receives_slovak(self):
        result = _chat("Potrebujem stornovat objednavku", "v232a-sk-escalation")
        assert result.get("support_escalation") is True
        assert m.detect_query_language("Potrebujem stornovat objednavku") == "sk"
        assert "eshop@foodland.sk" in result["answer"]

    def test_no_slovak_corpus_question_is_misdetected_as_english(self, corpus):
        """The mirror risk, and the reason Slovak "my" (= "we") was
        deliberately excluded from the marker set: a Slovak customer must
        never start receiving English text."""
        flipped = [q for q in corpus if m.detect_query_language(q) == "en"]
        assert flipped == [], f"Slovak questions misdetected as English: {flipped[:5]}"

    def test_ambiguous_slovak_pronoun_is_not_an_english_marker(self):
        assert "my" not in m.EN_LANGUAGE_MARKERS

    def test_every_new_english_marker_is_present(self):
        for marker in NEW_EN_MARKERS:
            assert marker in m.EN_LANGUAGE_MARKERS, marker

    def test_the_two_hit_threshold_is_unchanged(self):
        """A single English product name must not flip the language."""
        assert m.detect_query_language("wasabi") == "sk"
        assert m.detect_query_language("rice paper") == "sk"


# --------------------------------------------------------------------------
# Scope boundaries V2.32a deliberately did not cross
# --------------------------------------------------------------------------
class TestDeliberateScopeBoundaries:
    def test_product_storage_was_not_routed_to_faq(self):
        """`data/knowledge.json` has no product-storage record, so routing
        it to FAQ would recreate exactly the ROOT-08 fall-through defect
        V2.31c fixed: reach FAQ, find nothing, fall through to product
        search. Reported as an open gap instead."""
        assert sr.support_topic("Ako mam skladovat kimchi?") is None

    def test_the_grounded_promotions_question_already_worked(self):
        """No promotions topic was added because the corpus-attested
        question already routes correctly and retrieval already answers
        it. Adding markers for phrasings nobody has asked would be scope
        creep on unverified need."""
        question = "Ako sa dozviem o akciach a zlavach?"
        assert m.is_faq_intent(question) is True
        answer = m.best_direct_faq_answer(question, m.knowledge) or ""
        assert "newsletter" in normalize(answer)
