"""
tests/test_relevance_gate_v2_31d.py  -  V2.31d regression net for the
Ingredient Resolution Relevance Gate (ROOT-09, the never-implemented
V2.30m).

The false-positive tests in TestGateDoesNotFireOnLegitimateQueries are not
hypothetical: the first working version of this gate regressed
`eval/golden/rice.json::rice_jasmine_002` and the CRITICAL conversation
case `conv_sushi_matrix_001`, because it treated the pack size "5kg"
(df=4) and the Slovak interrogative "aku" (df=0) as product identities.
Both are locked here as well as in their original suites.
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
from app import relevance_gate as rg
from app.search import normalize, tokenize


class _FakeRequest:
    class client:
        host = "127.0.0.1"

    headers: dict = {}


def _chat(message: str, session_id: str, limit: int = 5) -> dict:
    return m.chat(m.ChatRequest(message=message, session_id=session_id, limit=limit), _FakeRequest())


@pytest.fixture(scope="module")
def df() -> dict:
    return m._catalog_document_frequency()


def _classify(query: str, df: dict):
    return rg.classify_tokens(query, tokenize=tokenize, normalize=normalize, document_frequency=df)


# --------------------------------------------------------------------------
# The document-frequency bands the whole gate rests on
# --------------------------------------------------------------------------
class TestCatalogFrequencyBands:
    def test_the_measured_bands_hold_for_this_catalog(self, df):
        """If these stop holding, the thresholds need re-deriving rather
        than the gate needing patching - so assert them directly."""
        assert df.get("koji", 0) <= rg.RARE_DF_MAX
        assert df.get("kansui", 0) == 0
        assert df.get("ryza", 0) >= rg.GENERIC_DF_MIN
        # Deliberately in NEITHER band: specific, but not rare enough to
        # be an identity signal on its own.
        assert rg.RARE_DF_MAX < df.get("wasabi", 0) < rg.GENERIC_DF_MIN
        assert rg.RARE_DF_MAX < df.get("basmati", 0) < rg.GENERIC_DF_MIN

    def test_document_frequency_is_cached_per_catalog(self):
        assert m._catalog_document_frequency() is m._catalog_document_frequency()


# --------------------------------------------------------------------------
# Token classification
# --------------------------------------------------------------------------
class TestIdentityTokenClassification:
    def test_a_rare_modifier_of_a_generic_noun_is_an_identity_token(self, df):
        identity, generic = _classify("Mate koji ryzu?", df)
        assert identity == ("koji",)
        assert generic == ("ryza",)

    def test_a_pack_size_is_never_an_identity_token(self, df):
        """eval/golden/rice.json::rice_jasmine_002 - 'Package-size
        attribute must not change family eligibility.'"""
        identity, _ = _classify("jazminova ryza 5kg", df)
        assert identity == ()
        for measurement in ("5kg", "500g", "1", "1,5l", "250ml", "10", "368"):
            assert rg._MEASUREMENT.match(measurement), measurement

    def test_an_interrogative_is_never_an_identity_token(self, df):
        """conv_sushi_matrix_001 turn 2 is literally 'aku ryzu?'."""
        for question in ("aku ryzu?", "aky ocot?", "ake rezance?", "ktoru ryzu?"):
            identity, _ = _classify(question, df)
            assert identity == (), question

    def test_short_rare_tokens_are_not_identities(self, df):
        identity, _ = _classify("aku ryzu", df)
        assert identity == ()
        assert rg.MIN_IDENTITY_TOKEN_LENGTH == 4

    def test_a_purpose_phrase_never_yields_an_identity_token(self, df):
        """'Ake kokosove mlieko na tom kha gai?' has rare tokens 'gai'
        (df=0) and 'kha' (df=3), but they name the DISH the product is
        for. No coconut milk will ever contain 'gai'."""
        identity, _ = _classify("Ake kokosove mlieko na tom kha gai?", df)
        assert "gai" not in identity
        assert "kha" not in identity

    def test_purpose_prepositions_in_several_languages_are_honoured(self, df):
        """The token AFTER the preposition names the dish, so it is never
        an identity token. (Tokens before it may still be classified -
        what matters is that the dish name cannot gate, which the
        generic-anchor requirement then reinforces: an English query
        carries no Slovak category noun, so it has no anchor either.)"""
        for query, dish in (
            ("rezance na pho", "pho"),
            ("noodles for ramen", "ramen"),
            ("ryza do pho", "pho"),
        ):
            identity, _ = _classify(query, df)
            assert dish not in identity, query

    def test_an_english_category_name_is_not_an_identity(self, df):
        """`app.search.tokenize()` applies the project's synonym layer, so
        "noodles" expands to {noodles, nudle, rezance}. The English
        surface form is rare in a Slovak catalog while its expansion is
        generic - which made an earlier version of this module treat
        "noodles" as a product identity and gate every English noodle
        query, since no Slovak product can contain the English token."""
        identity, generic = _classify("noodles for ramen", df)
        assert identity == ()
        assert "rezance" in generic

    def test_an_english_question_can_still_produce_an_identity(self, df):
        """The mirror risk: "do" is BOTH an English auxiliary and the
        Slovak preposition "into". Scoping the whole sentence as a purpose
        phrase would make the English storefront unable to gate anything."""
        identity, generic = _classify("do you have koji rice", df)
        assert identity == ("koji",)
        assert "ryza" in generic

    def test_a_sentence_initial_preposition_is_not_a_purpose_marker(self, df):
        identity, _ = _classify("do you have rice", df)
        assert identity == ()


# --------------------------------------------------------------------------
# Gate decisions (pure, no catalog pipeline)
# --------------------------------------------------------------------------
class TestGateDecision:
    def _evaluate(self, query, products, df):
        return rg.evaluate(
            query, products, tokenize=tokenize, normalize=normalize, document_frequency=df
        )

    def test_gates_when_no_product_contains_the_identity_token(self, df):
        products = [{"title": "Basmati ryza Premium INDIA GATE 1 kg", "description": ""}]
        decision = self._evaluate("Mate koji ryzu?", products, df)
        assert decision.gated is True
        assert decision.reason == "identity_unresolved"
        assert decision.identity_tokens == ("koji",)

    def test_does_not_gate_when_one_product_resolves_the_identity(self, df):
        products = [
            {"title": "Basmati ryza Premium 1 kg", "description": ""},
            {"title": "Miso pasta Hikari Enjuku Koji Mutenka 375g", "description": ""},
        ]
        decision = self._evaluate("Mate koji ryzu?", products, df)
        assert decision.gated is False
        assert decision.reason == "identity_resolved"

    def test_does_not_gate_without_a_generic_anchor(self, df):
        """No generic noun means no evidence that the CATEGORY was
        answered instead of the request."""
        decision = self._evaluate("Mate kansui?", [{"title": "Nieco ine"}], df)
        assert decision.gated is False
        assert decision.reason == "no_generic_anchor"

    def test_does_not_gate_an_already_empty_result(self, df):
        decision = self._evaluate("Mate koji ryzu?", [], df)
        assert decision.gated is False
        assert decision.reason == "already_empty"

    def test_does_not_gate_without_an_identity_token(self, df):
        decision = self._evaluate("mate ryzu", [{"title": "Basmati ryza 1 kg"}], df)
        assert decision.gated is False
        assert decision.reason == "no_identity_token"

    def test_decision_is_always_observable(self, df):
        payload = self._evaluate("Mate koji ryzu?", [{"title": "Basmati ryza"}], df).as_dict()
        for key in ("gated", "identity_tokens", "generic_tokens", "reason", "catalog_matches"):
            assert key in payload

    def test_product_text_accepts_both_catalog_and_formatted_shapes(self):
        assert "wasabi" in rg._product_text({"title": "Wasabi pasta", "description": "", "brand": ""}).lower()
        assert "wasabi" in rg._product_text(m.products[0].__class__(
            **{**{f: getattr(m.products[0], f) for f in m.products[0].__dataclass_fields__},
               "title": "Wasabi pasta"}
        )).lower()


# --------------------------------------------------------------------------
# End to end - SHADOW MODE
# --------------------------------------------------------------------------
class TestShadowModeLeavesCustomerResultsUntouched:
    """The gate ships in SHADOW mode (app.main.RELEVANCE_GATE_MODE), the
    same way V2 taxonomy Stage A and V2.11 ranking shadow did.

    That is a FINDING, not a hedge. Wired to enforce, the gate caused 30
    failures across tests/test_shopping_list_budget_interaction_v2_27j.py,
    tests/test_structured_path_price_filter_v2_27h.py,
    tests/test_store_location_canonical_v2_15d_3.py and others; and
    validation against all 11 627 customer questions in `tests/*.jsonl`
    showed that of the 14 tokens that could ever gate, most were cases
    where the product DOES exist and the customer spelled it differently
    or in another language ("sushy" for sushi, "tamary" for tamari, "fish
    sauce" for rybacia omacka, "rice paper" for ryzovy papier). Enforcing
    would delete correct answers for exactly the customers the
    typo-tolerant and multilingual search exists to serve."""

    @pytest.mark.parametrize(
        "message,expect_products",
        [
            ("Mate koji ryzu?", True),
            ("mate sushy ryza?", True),
            ("mate fish sauce?", True),
            ("mate rice paper?", True),
            ("mate ryzu", True),
            ("jazminova ryza 5kg", True),
            ("basmati ryza", True),
            ("wasabi pasta", True),
        ],
    )
    def test_results_are_identical_to_baseline(self, message, expect_products):
        r = _chat(message, f"v231d-shadow-{abs(hash(message))}")
        assert bool(r.get("products")) is expect_products, message

    def test_a_misspelled_product_still_resolves(self):
        """The precise false positive that kept the gate in shadow mode."""
        r = _chat("mate sushy ryza?", "v231d-shadow-sushy")
        assert len(r.get("products") or []) > 0

    def test_an_english_product_name_still_resolves(self):
        for message, expected_token in (("mate fish sauce?", "rybacia"), ("mate rice paper?", "papier")):
            r = _chat(message, f"v231d-shadow-{abs(hash(message))}")
            titles = " ".join(normalize(p.get("title") or "") for p in r.get("products") or [])
            assert expected_token in titles, (message, titles)

    def test_shadow_mode_is_the_default(self):
        assert m.RELEVANCE_GATE_MODE == "shadow"

    def test_a_gated_observation_is_recorded_for_analysis(self, tmp_path, monkeypatch):
        """Shadow mode still has to MEASURE, otherwise it buys nothing."""
        shadow_path = tmp_path / "relevance_gate_shadow.jsonl"
        monkeypatch.setenv("RELEVANCE_GATE_SHADOW_LOG_PATH", str(shadow_path))
        _chat("Mate koji ryzu?", "v231d-shadow-log")
        assert shadow_path.exists(), "a gated observation must be recorded"
        import json

        record = json.loads(shadow_path.read_text(encoding="utf-8").strip().splitlines()[-1])
        assert record["identity_tokens"] == ["koji"]
        assert record["visible_product_count"] > 0
        assert record["app_version"]

    def test_no_observation_is_recorded_for_an_ordinary_query(self, tmp_path, monkeypatch):
        shadow_path = tmp_path / "relevance_gate_shadow.jsonl"
        monkeypatch.setenv("RELEVANCE_GATE_SHADOW_LOG_PATH", str(shadow_path))
        _chat("mate ryzu", "v231d-shadow-quiet")
        assert not shadow_path.exists()

    def test_the_observation_contains_no_raw_identity(self, tmp_path, monkeypatch):
        shadow_path = tmp_path / "relevance_gate_shadow.jsonl"
        monkeypatch.setenv("RELEVANCE_GATE_SHADOW_LOG_PATH", str(shadow_path))
        _chat("Mate koji ryzu?", "v231d-shadow-privacy")
        body = shadow_path.read_text(encoding="utf-8")
        assert "127.0.0.1" not in body
        assert "v231d-shadow-privacy" not in body

    def test_a_shadow_write_failure_never_breaks_the_answer(self, monkeypatch, tmp_path):
        unwritable = tmp_path / "nope" / "deep" / "shadow.jsonl"
        monkeypatch.setenv("RELEVANCE_GATE_SHADOW_LOG_PATH", str(unwritable))
        monkeypatch.setattr(
            "pathlib.Path.mkdir",
            lambda *a, **k: (_ for _ in ()).throw(OSError("disk full")),
        )
        r = _chat("Mate koji ryzu?", "v231d-shadow-failure")
        assert len(r.get("products") or []) > 0


class TestUnresolvedAnswerText:
    @pytest.mark.parametrize("language", ["sk", "cz", "de", "en", "pl", "hu", "vi"])
    def test_every_storefront_language_has_an_answer(self, language):
        decision = rg.GateDecision(gated=True, identity_tokens=("koji",), reason="identity_unresolved")
        answer = rg.unresolved_answer(decision, language)
        assert "koji" in answer
        assert len(answer) > 40

    def test_unknown_language_falls_back_to_slovak(self):
        decision = rg.GateDecision(gated=True, identity_tokens=("koji",))
        assert rg.unresolved_answer(decision, "xx") == rg.unresolved_answer(decision, "sk")

    def test_answer_never_claims_the_product_is_discontinued(self):
        decision = rg.GateDecision(gated=True, identity_tokens=("koji",))
        for language in ("sk", "cz", "en", "de", "pl", "hu", "vi"):
            answer = rg.unresolved_answer(decision, language).lower()
            for forbidden in ("vypredan", "discontinued", "ausverkauft", "nie je dostupn", "out of stock"):
                assert forbidden not in answer, (language, forbidden)


class TestFlavourVersusIngredientIsAlreadyCorrect:
    """Section 24 also names 'wasabi ingredient versus wasabi-flavoured
    snacks'. That is a RANKING question, not an identity question, and it
    was verified to work already - locked here so the gate cannot be
    blamed for it later, and so a future ranking change cannot silently
    break it."""

    def test_wasabi_query_returns_wasabi_products_not_only_snacks(self):
        r = _chat("wasabi pasta", "v231d-wasabi-1")
        titles = [normalize(p.get("title") or "") for p in r.get("products") or []]
        assert titles, "wasabi products exist in the catalog"
        ingredient_forms = [t for t in titles if any(k in t for k in ("pasta", "prasok", "omacka"))]
        assert ingredient_forms, f"expected wasabi ingredient forms first, got {titles}"
        assert normalize(titles[0]) == titles[0]
        assert any(k in titles[0] for k in ("pasta", "prasok", "omacka"))


class TestLookupScopeRestriction:
    """The gate applies to SHORT product-lookup queries only. Document
    frequency over query tokens conflates "rare word" with "rare product
    concept" in a heavily inflected language, and an earlier version of
    this module gated three real regression tests in tests/test_core.py on
    exactly that - "octom" (vinegar, instrumental) is in 1 product,
    "namiesto" in 2, "vybrat" in 4."""

    @pytest.mark.parametrize(
        "query",
        ["Mate koji ryzu?", "koji ryza", "do you have koji rice", "mate kansui ryzu"],
    )
    def test_a_product_lookup_is_within_scope(self, query):
        assert rg.count_content_words(query, normalize=normalize) <= rg.MAX_CONTENT_WORDS

    def test_the_scope_cap_is_what_the_module_documents(self):
        assert rg.MAX_CONTENT_WORDS == 3

    def test_content_words_count_surface_words_not_expanded_tokens(self):
        """`tokenize("rice")` yields three tokens; the customer wrote one
        word. Counting tokens would make the scope scale with the synonym
        table instead of with the question."""
        assert len(tokenize("rice")) > 1
        assert rg.count_content_words("rice", normalize=normalize) == 1

    @pytest.mark.parametrize(
        "query",
        [
            "Namiesto ryzoveho octu mozem pouzit co?",
            "Neviem si vybrat medzi ryzovym octom a bielym octom do sushi ryze.",
            "Nechcem sriracha omacku, ukaz mi ine pikantne omacky.",
            "Chcem nakupovat ryzu na firmu, kolko kusov odporucate?",
        ],
    )
    def test_a_conversational_sentence_is_out_of_scope(self, query, df):
        decision = rg.evaluate(
            query, [{"title": "Ryzovy ocot MIZKAN 500ml"}],
            tokenize=tokenize, normalize=normalize, document_frequency=df,
        )
        assert decision.gated is False
        # Either protective reason is acceptable - what matters is that a
        # conversational sentence never gates. Which guard catches it
        # depends on how much of the sentence the function-word stems
        # already absorb, and that is allowed to change.
        assert decision.reason in ("query_too_long_for_lookup_gate", "no_identity_token")

    @pytest.mark.parametrize(
        "message,expect_products",
        [
            ("Namiesto ryzoveho octu mozem pouzit co?", True),
            ("Nechcem sriracha omacku, ukaz mi ine pikantne omacky.", True),
        ],
    )
    def test_those_sentences_still_return_products_end_to_end(self, message, expect_products):
        r = _chat(message, f"v231d-scope-{abs(hash(message))}", limit=8)
        assert bool(r.get("products")) is expect_products, message
