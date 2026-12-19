"""
app/relevance_gate.py  -  V2.31d: the Ingredient Resolution Relevance Gate
that V2.30m specified and that was never implemented.

STATUS AT BASELINE. `grep -rn "2\\.30m|relevance_gate|Relevance Gate"` over
the whole repository returned ZERO matches: no module, no test, no
document (docs/v2_31/V2_31_BASELINE_AUDIT.md, ROOT-09). So this is a first
implementation, not a preservation.

THE DEFECT, MEASURED. A customer asked *"Mate koji ryzu?"* (do you have
koji rice - a specific fermented-rice ingredient). Against this exact
code the assistant answered with a rice-category summary and five basmati
products:

    FL_10176 basmati ryza premium india gate 1 kg
    FL_10274 basmati ryza exotic extra india gate 1 kg
    ...

Token frequencies over `data/products.json` explain it exactly:

    koji   -> 3 products out of 2140  (0.14 %)
    ryza   -> 299 products            (13.97 %)

Retrieval matched the generic category noun and silently dropped the one
token that carried the customer's actual request. None of the five
returned products is koji rice; none of them contains "koji" at all. The
customer was shown confident, well-formatted, wrong products.

THE RULE. If a query carries a RARE, identity-bearing token and not one
returned product contains it, while the products matched only a GENERIC
category noun, then the result set does not answer the question. Returning
nothing plus an honest "we do not appear to carry this" is better than
returning five products the customer did not ask for.

RARE vs GENERIC IS MEASURED, NOT LISTED. Both are document frequency over
the live catalog, so the gate adapts as the assortment changes and there
is no hand-maintained word list to drift. "koji" (3) is rare; "ryza"
(299) is generic; "basmati" (21) and "wasabi" (18) sit between the two
bands and are deliberately in NEITHER, so the gate stays silent on them.

DELIBERATELY NARROW. Four separate conditions must all hold (see
`evaluate`). Each one exists to stop a specific false positive that was
found while building this:

  * Purpose phrases are excluded. "Ake kokosove mlieko na tom kha gai?"
    has rare tokens "gai" (0) and "kha" (3) - but they name the DISH the
    product is for, not the product. No coconut milk will ever contain
    "gai", and gating that query would delete a correct answer. Rare
    tokens appearing after a purpose preposition (na/do/pre/k/for/to)
    are therefore never identity tokens.
  * Pure numbers are excluded. "Teriyaki omacka bezlepkova LEE KUM KEE
    368 g" has "368" at df=2 - a pack size, not an identity.
  * The gate needs a generic anchor. It only fires when the returned
    products matched a genuinely generic token, i.e. when the symptom is
    specifically "answered the category instead of the request".
  * It runs on the plain product-search arm only, never on
    related/replacement/article/cross-sell/recipe branches, which resolve
    their subject by their own means.

WHAT IT DOES NOT CLAIM TO FIX. The flavour-versus-ingredient distinction
Section 24 also names ("wasabi ingredient versus wasabi-flavoured snacks")
is a RANKING question, not an identity question, and was verified to work
already: `wasabi pasta` returns wasabi paste, powder and sauce before
wasabi crackers. This gate would not improve it and does not touch it.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any
from collections.abc import Iterable, Sequence

#: A token is an identity candidate when it appears in at most this many
#: products. "koji" = 3, "kansui" = 0, "edamame" = 3. Set from the
#: measured distribution, not from a round number: the gap between the
#: identity tokens in the audit (0-3) and the next-nearest specific token
#: ("wasabi" 18, "basmati" 21) is wide, and 5 sits inside it with room on
#: both sides.
RARE_DF_MAX = 5

#: A token is a generic category noun when it appears in at least this
#: many products. "ryza" = 299, "omacka" = 347, "rezance" = 209. 150 of
#: 2140 is ~7 % of the catalog - far above any brand or specific
#: ingredient, and comfortably below the category nouns observed.
GENERIC_DF_MIN = 150

#: Prepositions that introduce a PURPOSE rather than a product identity.
#: A rare token after one of these names the dish/occasion the product is
#: for ("na tom kha gai", "do pho", "for ramen") and must never gate.
_PURPOSE_PREPOSITIONS: frozenset[str] = frozenset(
    {"na", "do", "pre", "k", "ku", "pri", "for", "to", "with", "s", "so", "zum", "fur"}
)

#: The gate only applies to a SHORT product-lookup query - at most this
#: many content words after function words and measurements are removed.
#:
#: This is the single most important scope restriction in the module, and
#: it was derived from measurement, not taste. Document frequency over
#: QUERY tokens conflates "rare word" with "rare product concept", because
#: Slovak is heavily inflected and a query's word forms do not match the
#: catalog's: "octom" (vinegar, instrumental) appears in 1 product,
#: "namiesto" (instead of) in 2, "vybrat" (to choose) in 4 - all of which
#: an earlier version of this module read as product identities. It gated
#: three real regression tests in tests/test_core.py on exactly that:
#:
#:   "Namiesto ryzoveho octu mozem pouzit co?"                  5 content words
#:   "Neviem si vybrat medzi ryzovym octom a bielym octom ..."  9 content words
#:   "Nechcem sriracha omacku, ukaz mi ine pikantne omacky."    7 content words
#:
#: while every genuine case is two or three:
#:
#:   "Mate koji ryzu?"          2      "do you have koji rice"   3
#:
#: The separation is clean with room on both sides. A conversational
#: sentence is a job for the existing routing cascade, which already
#: understands substitution, exclusion and decision-help framing; this
#: gate's job is only the bare "<modifier> <category>" lookup.
MAX_CONTENT_WORDS = 3

#: An identity token must be at least this long. A rare THREE-letter token
#: is far more often a question word or a fragment than a product
#: identity: the Slovak interrogatives "aku"/"aky"/"ake"/"aka" all have
#: df=0 in this catalog, and "aku ryzu?" ("which rice?") was gated by an
#: earlier version of this module - caught by
#: eval/conversations/v29_sushi_matrix.json's critical case, not by
#: inspection. Every genuine identity term in the audit is four or more
#: characters (koji, nori, miso, udon, kansui, edamame).
MIN_IDENTITY_TOKEN_LENGTH = 4

#: Question words, verbs and modifiers that are never product identities,
#: independent of how rare they happen to be in the catalog. Matched as a
#: PREFIX, because Slovak declension changes endings while the stem stays
#: put: one entry "dobr" covers dobry/dobra/dobre/dobru/dobrou/dobreho,
#: where an exact-form list needs six and still misses the seventh. An
#: exact-form list was tried first and leaked "dobru" after already
#: leaking "aku", "kupit" and "octom" - each caught by a different
#: regression test, which is what motivated the switch.
#:
#: WHY A LIST AT ALL. Document frequency cannot separate "rare word" from
#: "rare product concept" in an inflected language: "kupit" (to buy) has
#: catalog df=0, exactly like "kansui". Two data-derived alternatives were
#: measured and rejected - prose frequency over `data/knowledge.json`
#: (644 documents: "namiesto", "neviem" and "nechcem" all score 0,
#: identically to "kansui"), and raw frequency over the 11 627 customer
#: questions in `tests/*.jsonl` (which surfaces genuine ingredient names -
#: gochujang, tamari, mirin, onigiri - alongside the verbs, so it cannot
#: be applied unfiltered). The stems below were SEEDED from that corpus
#: and then curated to language words only; `tests/test_relevance_gate_
#: v2_31d.py` re-validates the result against all 11 627 questions.
#:
#: Deliberately GENEROUS, because the two error directions are not
#: symmetric: a word wrongly listed here only makes the gate stay silent
#: (baseline behaviour, nothing lost), while a word wrongly treated as an
#: identity deletes a correct answer.
#:
#: Each stem is at least four characters, so it cannot swallow a short
#: ingredient name by accident.
_FUNCTION_STEMS: tuple[str, ...] = (
    # interrogatives / determiners
    "ktor", "akeho", "akej", "akom", "akou", "kolk", "prec", "kedy",
    "comu", "coho", "tent", "tiet", "tak", "tejto",
    # having / selling / offering
    "mate", "mame", "nemate", "nemam", "maju", "predav", "predat", "ponuk",
    # finding / showing
    "dostan", "dostat", "zohnat", "najd", "najst", "hlada", "ukaz", "pozri",
    "vidiet", "vidim",
    # wanting / needing / choosing / doing
    "chce", "nechce", "potrebuj", "treba", "potreb", "kupi", "nakupi",
    "objedna", "vybra", "vyber", "neviem", "viete", "vies", "pouzi",
    "robit", "spravi", "uvari", "nahradi", "odporuc", "radi",
    # connectives / evaluative modifiers
    "namiesto", "este", "volac", "niec", "nejak", "prosim", "dakuj",
    "lepsi", "najlepsi", "vhodn", "dobr", "zly", "iny", "ina", "ine",
    "ineho", "inej", "inu", "bielym", "biel", "cierny", "cierna",
    "velmi", "trochu", "aspon", "radsej", "mozno", "mozem", "mozete",
    # case forms of "ocot" that are rare in product TITLES but common in
    # questions (the catalog writes "ocot"/"octu", a customer writes
    # "octom"/"octe")
    "octom", "octe", "octov",
    # English
    "have", "need", "want", "which", "what", "where", "when", "does",
    "sell", "there", "your", "this", "that", "some", "any", "show",
    "find", "look", "recommend", "instead", "better", "best", "suitab",
    "good", "buy", "order", "please", "thank", "know", "choos", "replac",
    "make", "cook", "with", "without", "would", "could", "should",
)

#: A measurement, not an identity: a bare number OR a number with a unit
#: glued to it. "jazminova ryza 5kg" tokenizes "5kg" at df=4, which an
#: earlier version of this module treated as an identity token and gated -
#: caught by eval/golden/rice.json::rice_jasmine_002, whose whole point is
#: that "Package-size attribute must not change family eligibility."
_MEASUREMENT = re.compile(r"^\d+(?:[.,]\d+)?(?:kg|g|mg|ml|cl|dl|l|ks|x|ct|pcs|pack)?$")


@dataclass(frozen=True)
class GateDecision:
    """Why the gate did or did not fire. Always returned, so the decision
    is observable in analytics instead of being an invisible filter."""

    gated: bool
    identity_tokens: tuple[str, ...] = ()
    generic_tokens: tuple[str, ...] = ()
    reason: str = "not_applicable"
    catalog_matches: int = 0

    def as_dict(self) -> dict:
        return {
            "gated": self.gated,
            "identity_tokens": list(self.identity_tokens),
            "generic_tokens": list(self.generic_tokens),
            "reason": self.reason,
            "catalog_matches": self.catalog_matches,
        }


NOT_APPLICABLE = GateDecision(gated=False, reason="not_applicable")


def _product_text(product: Any) -> str:
    """Searchable text of a product, accepting either the `Product`
    dataclass (catalog) or the formatted dict (`format_product()` output),
    because both shapes reach this gate from different call sites."""
    if isinstance(product, dict):
        title = product.get("title") or ""
        description = product.get("description") or ""
        brand = product.get("brand") or ""
    else:
        title = getattr(product, "title", "") or ""
        description = getattr(product, "description", "") or ""
        brand = getattr(product, "brand", "") or ""
    return f"{title} {description} {brand}"


def build_document_frequency(products: Sequence[Any], tokenize) -> dict[str, int]:
    """How many products each token appears in. One pass over the catalog;
    the caller caches it per catalog version (see
    `app.main._catalog_document_frequency`), so this is not per-request
    work."""
    frequency: dict[str, int] = {}
    for product in products:
        for token in set(tokenize(_product_text(product))):
            frequency[token] = frequency.get(token, 0) + 1
    return frequency


def _is_function_word(token: str) -> bool:
    """True when `token` starts with any known function-word stem.

    Prefix matching, not exact matching: Slovak declension changes the
    ending ("dobry" / "dobru" / "dobrou") while the stem is stable, and
    an exact-form list leaked a new case form on three separate
    occasions during development."""
    return any(token.startswith(stem) for stem in _FUNCTION_STEMS)


def count_content_words(query: str, *, normalize) -> int:
    """Surface content words: the query minus function words,
    measurements and one- or two-letter fragments.

    Counts SURFACE words, not tokens: `tokenize()` expands synonyms, so
    one written word can become three tokens ("rice" -> rice, ryza,
    ryzovy) and a token count would scale with the synonym table rather
    than with how much the customer actually wrote."""
    words = re.sub(r"[^a-z0-9]+", " ", normalize(query or "")).split()
    return sum(
        1
        for word in words
        if len(word) >= 3 and not _is_function_word(word) and not _MEASUREMENT.match(word)
    )


def _is_category_synonym(token: str, tokenize, document_frequency: dict[str, int]) -> bool:
    """True when `token` is just another NAME for a generic category.

    `app.search.tokenize()` applies the project's synonym layer, so an
    English query expands into Slovak: "noodles for ramen" tokenizes to
    {noodles, nudle, rezance, ramen}. "noodles" itself is rare in a
    Slovak catalog (no product title contains the English word) while its
    expansion "rezance" is generic - which made an earlier version of this
    module classify "noodles" as a product IDENTITY and gate every
    English noodle query, since no Slovak product can ever contain the
    English token.

    The test is the synonym layer's own answer: expand the single token on
    its own, and if that expansion reaches a generic category noun, the
    token is a category alias rather than an identity. "koji" expands to
    {koji} and stays an identity; "kansui" likewise."""
    try:
        expansions = set(tokenize(token))
    except Exception:  # pragma: no cover - tokenize is pure, this is belt and braces
        return False
    expansions.discard(token)
    return any(document_frequency.get(expansion, 0) >= GENERIC_DF_MIN for expansion in expansions)


def classify_tokens(
    query: str,
    *,
    tokenize,
    normalize,
    document_frequency: dict[str, int],
) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """Split a query's tokens into (identity candidates, generic nouns).

    A token is an identity candidate when it is rare in the catalog, is
    not a number, is not a function word, and does NOT sit inside a
    purpose phrase. Purpose detection works on the normalized surface
    string rather than on the token list because the token list is
    order-free and stemmed: whether "gai" followed "na" is a fact about
    the sentence, not about the bag of tokens."""
    normalized = " " + re.sub(r"[^a-z0-9]+", " ", normalize(query or "")).strip() + " "
    surface = normalized.split()

    purpose_scoped: set[str] = set()
    for index, word in enumerate(surface):
        # A purpose phrase always FOLLOWS the thing it qualifies
        # ("rezance na pho"), so a preposition in first position is never
        # one. The check matters: English "do you have koji rice" starts
        # with "do", which is also the Slovak preposition "into" - without
        # this, every English question beginning with "do"/"to" had its
        # entire content purpose-scoped and could never produce an
        # identity token at all.
        if index > 0 and word in _PURPOSE_PREPOSITIONS:
            # Everything after a purpose preposition describes what the
            # product is FOR. Bounded to the rest of the clause.
            purpose_scoped.update(surface[index + 1 :])

    identity: list[str] = []
    generic: list[str] = []
    for token in tokenize(query or ""):
        if _is_function_word(token) or _MEASUREMENT.match(token):
            continue
        frequency = document_frequency.get(token, 0)
        if frequency >= GENERIC_DF_MIN:
            if token not in generic:
                generic.append(token)
            continue
        if (
            frequency <= RARE_DF_MAX
            and len(token) >= MIN_IDENTITY_TOKEN_LENGTH
            and token not in purpose_scoped
            and token not in identity
            and not _is_category_synonym(token, tokenize, document_frequency)
        ):
            identity.append(token)
    return tuple(identity), tuple(generic)


def evaluate(
    query: str,
    returned_products: Iterable[Any],
    *,
    tokenize,
    normalize,
    document_frequency: dict[str, int],
) -> GateDecision:
    """Decide whether `returned_products` actually resolve `query`.

    All four conditions must hold for the gate to fire:
      1. the query has at least one identity token,
      2. the query also has at least one generic category noun (the
         symptom is "answered the category instead of the request"),
      3. the result set is non-empty, and
      4. NOT ONE returned product contains ANY identity token.
    """
    content_words = count_content_words(query, normalize=normalize)
    if content_words > MAX_CONTENT_WORDS:
        return GateDecision(gated=False, reason="query_too_long_for_lookup_gate")

    identity, generic = classify_tokens(
        query, tokenize=tokenize, normalize=normalize, document_frequency=document_frequency
    )
    if not identity:
        return GateDecision(gated=False, reason="no_identity_token", generic_tokens=generic)
    if not generic:
        # Without a generic anchor there is no evidence that the category
        # was answered instead of the request - the result may simply be
        # a legitimately broad match.
        return GateDecision(
            gated=False, reason="no_generic_anchor", identity_tokens=identity
        )

    products = list(returned_products)
    if not products:
        return GateDecision(
            gated=False,
            reason="already_empty",
            identity_tokens=identity,
            generic_tokens=generic,
        )

    for product in products:
        product_tokens = set(tokenize(_product_text(product)))
        if any(token in product_tokens for token in identity):
            return GateDecision(
                gated=False,
                reason="identity_resolved",
                identity_tokens=identity,
                generic_tokens=generic,
                catalog_matches=len(products),
            )

    return GateDecision(
        gated=True,
        reason="identity_unresolved",
        identity_tokens=identity,
        generic_tokens=generic,
        catalog_matches=0,
    )


# --- Customer-facing answer -----------------------------------------------
# Honest and specific: names what was not found, does not pretend the
# product exists, does not invent a substitute, and invites the customer to
# rephrase or ask for an alternative. Never claims the product is
# discontinued or unavailable - only that it was not found in the catalog
# this assistant can see (Section 22/24).

_UNRESOLVED_ANSWER: dict[str, str] = {
    "sk": (
        "Pod názvom „{term}“ som v našom sortimente nenašla konkrétny produkt. "
        "Nechcem vám ponúknuť niečo iné a tváriť sa, že je to ono - "
        "skúste prosím názov napísať inak, uviesť značku, alebo mi napíšte, "
        "na čo to potrebujete, a nájdem vhodnú alternatívu."
    ),
    "cz": (
        "Pod názvem „{term}“ jsem v našem sortimentu nenašla konkrétní produkt. "
        "Nechci vám nabídnout něco jiného a tvářit se, že je to ono - "
        "zkuste prosím název napsat jinak, uvést značku, nebo mi napište, "
        "na co to potřebujete, a najdu vhodnou alternativu."
    ),
    "en": (
        "I could not find a specific product called “{term}” in our range. "
        "I would rather not hand you something else and call it a match - "
        "try a different spelling or a brand name, or tell me what you need it for "
        "and I will look for a suitable alternative."
    ),
    "de": (
        "Unter dem Namen „{term}“ habe ich in unserem Sortiment kein passendes "
        "Produkt gefunden. Ich möchte Ihnen nichts anderes anbieten und so tun, als wäre "
        "es dasselbe - versuchen Sie bitte eine andere Schreibweise oder eine Marke, oder "
        "schreiben Sie mir, wofür Sie es brauchen."
    ),
    "pl": (
        "Pod nazwą „{term}” nie znalazlam konkretnego produktu w naszym asortymencie. "
        "Nie chce podsuwac czegos innego i udawac, ze to to samo - prosze sprobowac innej "
        "pisowni lub nazwy marki, albo napisac, do czego jest potrzebny."
    ),
    "hu": (
        "A(z) „{term}” neven nem talaltam konkret terméket a kinalatunkban. "
        "Nem szeretnek mast ajanlani helyette ugy, mintha ugyanaz lenne - probalja masik "
        "irasmoddal vagy markanevvel, vagy irja meg, mihez kellene."
    ),
    "vi": (
        "Toi khong tim thay san pham cu the ten “{term}” trong danh muc cua chung toi. "
        "Toi khong muon dua cho ban mot san pham khac va coi do la dung - ban thu viet ten "
        "theo cach khac hoac kem ten thuong hieu, hoac cho toi biet ban can dung de lam gi."
    ),
}


def unresolved_answer(decision: GateDecision, language: str = "sk") -> str:
    """The customer-facing text for a gated turn, in the storefront
    language. Falls back to Slovak, the house language."""
    term = " ".join(decision.identity_tokens) or "?"
    template = _UNRESOLVED_ANSWER.get((language or "sk").lower()) or _UNRESOLVED_ANSWER["sk"]
    return template.format(term=term)
