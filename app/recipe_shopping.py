"""
app/recipe_shopping.py  -  V2.8 RecipeShoppingPlan

Builds the structured shopping plan for one dish (Section 21-29): per
ingredient AVAILABLE/ALREADY_SATISFIED/NOT_AVAILABLE/OPTIONAL/UNKNOWN_MAPPING
status, coverage metrics kept separate (Section 22/23), basket satisfaction
(Section 56/57), and serving/package math that only ever activates on real
structured quantities (Section 24/25/29).

V2.30c (Grounded Recipe Scaling Pilot Activation) wires app.recipe_quantities'
fail-closed, APPROVED-only lookups into the per-ingredient loop below: for
every dish/ingredient NOT in that approved subset, quantity/package_count
stay None exactly as documented by docs/recipe-knowledge-audit.md and as
every dish behaved before this sprint. Only the pilot dishes' dish-level
APPROVED, ingredient-level APPROVED rows ever populate a real quantity.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from math import ceil

from app.feed import Product
from app.ingredients import ParsedQuantity, convert_to_base_unit, extract_requested_servings_lenient, scale_quantity
from app.product_normalizer import NormalizedProduct
from app.recipe_graph import (
    CATALOG_AVAILABLE,
    RecipeGraphIndex,
    resolve_ingredient_products,
)
from app.recipe_quantities import get_approved_ingredient_quantity, get_base_servings
from app.session_state import (
    TurnSignals,
    get_active_recipe,
    get_last_recipe_ingredient_concept,
    get_selected_ingredient_products,
    mark_ingredient_selected,
    rank_by_price_direction,
    set_last_recipe_ingredient_concept,
    set_recipe_servings,
    track_presentation,
)
from app.taxonomy import ProductTaxonomy

STATUS_AVAILABLE = "AVAILABLE"
STATUS_ALREADY_SATISFIED = "ALREADY_SATISFIED"
STATUS_NOT_AVAILABLE = "NOT_AVAILABLE"
STATUS_OPTIONAL = "OPTIONAL"
STATUS_UNKNOWN_MAPPING = "UNKNOWN_MAPPING"


@dataclass(frozen=True)
class PlanIngredient:
    ingredient_concept_id: str
    raw_text: str
    role: str
    requirement: str
    status: str
    selected_product_id: str | None = None
    candidate_product_ids: tuple[str, ...] = ()
    confidence: str = "UNKNOWN"
    quantity: ParsedQuantity | None = None
    package_count: int | None = None
    selected_package_count: int | None = None


@dataclass(frozen=True)
class RecipeShoppingPlan:
    dish_id: str
    dish_title: str
    recipe_id: str | None
    requested_servings: int | None
    ingredients: tuple[PlanIngredient, ...]
    not_available_ingredients: tuple[str, ...]
    ingredient_mapping_coverage: float
    required_ingredient_mapping_coverage: float
    catalog_product_coverage: float
    recipe_shopping_coverage: float
    missing_required_count: int
    optional_count: int
    base_servings: int | None = None


def build_recipe_shopping_plan(
    graph: RecipeGraphIndex,
    dish_id: str,
    products: list[Product],
    taxonomy_index: dict[str, ProductTaxonomy],
    normalized_index: dict[str, NormalizedProduct],
    *,
    servings: int | None = None,
    basket_product_ids: frozenset[str] = frozenset(),
) -> RecipeShoppingPlan | None:
    """Section 21 - returns None only when the dish itself isn't in the
    graph (caller should fall back to legacy recipe handling, Section 123)."""
    dish = graph.dishes_by_id.get(dish_id)
    recipe_ingredients = graph.recipe_ingredients_by_dish.get(dish_id)
    if dish is None or not recipe_ingredients:
        return None

    base_servings = get_base_servings(dish_id)

    # V2.30k - effective_price per candidate, built once for
    # best_value_product_id() below. Read-only view of the same `products`
    # list already passed in; no price filtering, no ranking signal.
    price_by_id: dict[str, float | None] = {product.id: product.effective_price for product in products}

    plan_ingredients: list[PlanIngredient] = []
    for recipe_ingredient in recipe_ingredients:
        resolution = resolve_ingredient_products(
            graph, recipe_ingredient.ingredient_concept_id, products, taxonomy_index, normalized_index,
        )
        satisfied_by_basket = bool(basket_product_ids & set(resolution.matching_product_ids))

        if satisfied_by_basket:
            status = STATUS_ALREADY_SATISFIED
        elif resolution.catalog_status == CATALOG_AVAILABLE:
            status = STATUS_AVAILABLE
        elif resolution.matching_product_ids:
            status = STATUS_UNKNOWN_MAPPING
        else:
            status = STATUS_NOT_AVAILABLE

        selected_product_id = resolution.matching_product_ids[0] if resolution.matching_product_ids else None

        # V2.30c (Section 11/13/17/21/26) - a real quantity only ever comes
        # from the fail-closed, APPROVED-only app.recipe_quantities lookup,
        # and only when this dish also has a sourced base_servings (Section
        # 6/18); every other row (any non-pilot dish, or a pilot dish's
        # NEEDS_AUTHORING/AUTHORED/REVIEWED/REJECTED row, or a dish missing
        # base_servings) stays quantity=None/package_count=None exactly as
        # documented by docs/recipe-knowledge-audit.md and as every dish
        # behaved before this sprint - no fabrication, no inference.
        parsed_quantity = None
        package_count = None
        selected_package_count = None
        approved_quantity = get_approved_ingredient_quantity(dish_id, recipe_ingredient.ingredient_concept_id)
        if approved_quantity is not None and base_servings is not None:
            # Section 21 - no requested servings yet this turn -> retain the
            # recipe's own base-servings quantity rather than inventing a
            # target; scale_quantity() (existing arithmetic, not duplicated)
            # only runs once a real target is known (Section 20/22/23/24).
            effective_quantity = (
                scale_quantity(approved_quantity.quantity, base_servings, servings)
                if servings
                else approved_quantity.quantity
            )
            parsed_quantity = ParsedQuantity(
                quantity=effective_quantity,
                unit=approved_quantity.unit,
                is_numeric=True,
                raw_text=f"{approved_quantity.quantity:g} {approved_quantity.unit}",
            )
            candidate_products = [
                normalized_index[pid] for pid in resolution.matching_product_ids if pid in normalized_index
            ]
            # V2.30e - package_count is computed against whichever
            # candidate best fits the required quantity (minimizes total
            # amount purchased), not necessarily selected_product_id's own
            # package. This never changes selected_product_id itself (the
            # product recommended to the customer stays exactly what it
            # was) - it only corrects the internal, non-customer-facing
            # package_count number (Section 26/27/28/29 still apply: None
            # whenever no candidate has a safe mass/volume, structured
            # package size).
            # V2.30k - this row has a real, grounded, scaled quantity, so
            # "which package should we actually recommend?" has a defined
            # answer: the cheapest candidate that covers it. Without this,
            # selected_product_id stayed plain first-match resolution order,
            # which for sushi meant recommending a EUR 55.93 20 kg catering
            # sack for 1200 g of rice and a EUR 43.43 20 L drum for 240 ml of
            # vinegar (V2.30f, section R - 8.4x overspend on that basket).
            # Strictly bounded: only rows that reach this block at all (dish
            # APPROVED + ingredient APPROVED + base_servings known) can move,
            # the choice is made only among this ingredient's OWN already-
            # resolved candidates, and None leaves the existing selection
            # untouched - so every ungrounded row, every non-pilot dish and
            # every culinary-unit row keeps today's product exactly.
            better_product_id = best_value_product_id(
                parsed_quantity, resolution.matching_product_ids, normalized_index, price_by_id,
            )
            if better_product_id is not None:
                selected_product_id = better_product_id
            package_count = best_fit_package_count(parsed_quantity, candidate_products)
            # V2.30i - unlike package_count (best-fit across ALL candidates,
            # Section 29 above), selected_package_count is computed only
            # against selected_product_id's own package - the specific
            # product the customer sees recommended right next to this
            # number (Section 21/26/27/28/29 still apply: None whenever
            # selected_product_id lacks a safe, structured package size).
            # This is the number customer-facing text (Section 77/78,
            # app.main) is allowed to surface - package_count itself never
            # is, since it can legitimately diverge from whatever product
            # is actually recommended.
            if selected_product_id is not None and selected_product_id in normalized_index:
                selected_package_count = package_count_for(parsed_quantity, normalized_index[selected_product_id])
            else:
                selected_package_count = None

        plan_ingredients.append(
            PlanIngredient(
                ingredient_concept_id=recipe_ingredient.ingredient_concept_id,
                raw_text=recipe_ingredient.raw_text,
                role=recipe_ingredient.role,
                requirement=recipe_ingredient.requirement,
                status=status,
                selected_product_id=selected_product_id,
                candidate_product_ids=resolution.matching_product_ids,
                confidence=resolution.confidence,
                quantity=parsed_quantity,
                package_count=package_count,
                selected_package_count=selected_package_count,
            )
        )

    not_available_text = graph.not_available_by_dish.get(dish_id, ())

    required = [ing for ing in plan_ingredients if ing.requirement == "REQUIRED"]
    optional = [ing for ing in plan_ingredients if ing.requirement != "REQUIRED"]
    mapped = [ing for ing in plan_ingredients if ing.status != STATUS_UNKNOWN_MAPPING]
    required_mapped = [ing for ing in required if ing.status != STATUS_UNKNOWN_MAPPING]
    in_catalog = [ing for ing in plan_ingredients if ing.status in {STATUS_AVAILABLE, STATUS_ALREADY_SATISFIED}]
    required_in_catalog = [ing for ing in required if ing.status in {STATUS_AVAILABLE, STATUS_ALREADY_SATISFIED}]
    missing_required = [ing for ing in required if ing.status == STATUS_NOT_AVAILABLE]

    total = len(plan_ingredients) or 1
    total_required = len(required) or 1

    recipe_id = dish.recipe_ids[0] if dish.recipe_ids else None

    return RecipeShoppingPlan(
        dish_id=dish_id,
        dish_title=dish.title,
        recipe_id=recipe_id,
        requested_servings=servings,
        ingredients=tuple(plan_ingredients),
        not_available_ingredients=tuple(not_available_text),
        ingredient_mapping_coverage=len(mapped) / total,
        required_ingredient_mapping_coverage=len(required_mapped) / total_required,
        catalog_product_coverage=len(in_catalog) / total,
        recipe_shopping_coverage=len(required_in_catalog) / total_required,
        missing_required_count=len(missing_required),
        optional_count=len(optional),
        base_servings=base_servings,
    )


def scale_plan_quantities(plan: RecipeShoppingPlan, target_servings: int) -> RecipeShoppingPlan:
    """Section 24 - only touches ingredients with a real structured numeric
    quantity (Section 25); everything else passes through unchanged. Given
    current recipe data (see docs/recipe-knowledge-audit.md), this is a
    no-op for every real dish today, but is tested against synthetic
    quantities to prove the arithmetic (tests/test_recipe_shopping.py)."""
    if not plan.requested_servings:
        return plan
    scaled: list[PlanIngredient] = []
    for ingredient in plan.ingredients:
        if ingredient.quantity and ingredient.quantity.is_numeric:
            scaled_value = scale_quantity(ingredient.quantity.quantity, plan.requested_servings, target_servings)
            new_quantity = ParsedQuantity(
                quantity=scaled_value, unit=ingredient.quantity.unit, is_numeric=True, raw_text=ingredient.quantity.raw_text,
            )
            scaled.append(_replace_quantity(ingredient, new_quantity))
        else:
            scaled.append(ingredient)
    return RecipeShoppingPlan(
        dish_id=plan.dish_id,
        dish_title=plan.dish_title,
        recipe_id=plan.recipe_id,
        requested_servings=target_servings,
        ingredients=tuple(scaled),
        not_available_ingredients=plan.not_available_ingredients,
        ingredient_mapping_coverage=plan.ingredient_mapping_coverage,
        required_ingredient_mapping_coverage=plan.required_ingredient_mapping_coverage,
        catalog_product_coverage=plan.catalog_product_coverage,
        recipe_shopping_coverage=plan.recipe_shopping_coverage,
        missing_required_count=plan.missing_required_count,
        optional_count=plan.optional_count,
        base_servings=plan.base_servings,
    )


def _replace_quantity(ingredient: PlanIngredient, quantity: ParsedQuantity) -> PlanIngredient:
    return PlanIngredient(
        ingredient_concept_id=ingredient.ingredient_concept_id,
        raw_text=ingredient.raw_text,
        role=ingredient.role,
        requirement=ingredient.requirement,
        status=ingredient.status,
        selected_product_id=ingredient.selected_product_id,
        candidate_product_ids=ingredient.candidate_product_ids,
        confidence=ingredient.confidence,
        quantity=quantity,
        package_count=ingredient.package_count,
        selected_package_count=ingredient.selected_package_count,
    )


def package_count_for(required: ParsedQuantity, package: NormalizedProduct) -> int | None:
    """Section 29 - ceil(required / package size), only when both convert
    to the same base unit (ml or g) and the package size is structured.
    Returns None (never a fabricated count) otherwise."""
    if not required.is_numeric or required.unit is None:
        return None
    package_size = getattr(package, "package_size", None)
    if package_size is None or not package_size.is_structured or package_size.value is None or not package_size.unit:
        return None
    required_base = convert_to_base_unit(required.quantity, required.unit)
    package_base = convert_to_base_unit(package_size.value, package_size.unit)
    if required_base is None or package_base is None:
        return None
    required_value, required_unit_class = required_base
    package_value, package_unit_class = package_base
    if required_unit_class != package_unit_class or package_value <= 0:
        return None
    return ceil(required_value / package_value)


def best_value_product_id(
    required: ParsedQuantity,
    candidate_product_ids: list[str],
    normalized_index: dict[str, NormalizedProduct],
    price_by_id: dict[str, float | None],
) -> str | None:
    """V2.30k - among the candidates ALREADY resolved for this ingredient
    (the same candidate list, in its existing order - never a broader
    search, never a re-ranking of anything else), returns the id of the
    one that costs LEAST to actually cover `required`:

        total_cost = effective_price * package_count_for(required, product)

    Returns None whenever no candidate has BOTH a usable structured,
    unit-compatible package size AND a known price - the caller then
    keeps its existing first-match selection completely unchanged
    (fail-closed, exactly like quantity/package_count themselves).

    Why cost and not purchased volume: best_fit_package_count() minimizes
    the AMOUNT bought, which is the right basis for an internal package
    count but the wrong basis for a recommendation - for tom_kha's
    1200 ml of coconut milk, 3 x 400 ml buys exactly 1200 ml yet costs
    EUR 8.13, while 2 x 1000 ml buys 2000 ml and costs EUR 7.88, so the
    volume-optimal package is the more expensive basket (V2.30f, section
    R). The customer cares what the basket costs, so this ranks on cost
    and leaves best_fit_package_count() untouched for its own purpose.
    (On the real catalog this row actually resolves to a third candidate
    again - 3 x 500 ml at EUR 5.55 - which neither of those two numbers
    would have found; the pair above is just the clearest illustration
    that cost and purchased volume disagree.)

    Ties on total cost break toward FEWER packages, then toward LESS
    total amount purchased, then toward the candidate's existing
    position - all deterministic, no catalog order dependence beyond the
    resolution order the caller already produced.
    """
    best_key: tuple[float, int, float] | None = None
    best_id: str | None = None
    for product_id in candidate_product_ids:
        product = normalized_index.get(product_id)
        if product is None:
            continue
        count = package_count_for(required, product)
        if count is None:
            continue
        price = price_by_id.get(product_id)
        if price is None or price <= 0:
            continue
        package_base = convert_to_base_unit(product.package_size.value, product.package_size.unit)
        if package_base is None:
            continue
        key = (price * count, count, count * package_base[0])
        if best_key is None or key < best_key:
            best_key = key
            best_id = product_id
    return best_id


def best_fit_package_count(required: ParsedQuantity, candidate_products: list[NormalizedProduct]) -> int | None:
    """V2.30e - among `candidate_products` (the SAME candidate set already
    resolved for this ingredient; never a broader search), evaluates
    package_count_for() against each and returns the count for whichever
    candidate minimizes total amount purchased (count * package size, in
    base units) - e.g. for a 400 g requirement, a 1 kg package (count=1,
    1000 g bought) beats a 20 kg package (count=1, 20000 g bought) even
    though both already give count=1.

    Ties on total purchased amount are broken toward the FEWER packages
    (e.g. 1 x 1000 ml and 4 x 250 ml both total exactly 1000 ml for an
    800 ml requirement - count=1 wins, since recommending 4 small bottles
    over 1 big one when they buy the identical amount is strictly worse,
    not better). Any remaining tie is broken by whichever candidate
    appears first in `candidate_products` (its existing, unchanged
    resolution order) - both purely deterministic, no re-ranking of the
    candidates themselves.

    This does NOT decide which product is recommended to the customer
    (selected_product_id is untouched, computed exactly as before,
    elsewhere) - it only picks which package size the internal,
    non-customer-facing package_count number is computed against. Still
    None whenever no candidate has a safe mass/volume, structured,
    unit-compatible package size (Section 26/27/28/29 of V2.30c)."""
    best_total_base: float | None = None
    best_count: int | None = None
    for product in candidate_products:
        count = package_count_for(required, product)
        if count is None:
            continue
        package_size = product.package_size
        package_base = convert_to_base_unit(package_size.value, package_size.unit)
        if package_base is None:
            continue
        package_value_base, _ = package_base
        total_base = count * package_value_base
        if (
            best_total_base is None
            or total_base < best_total_base
            or (total_base == best_total_base and count < best_count)
        ):
            best_total_base = total_base
            best_count = count
    return best_count


_SECTION_BY_STATUS = {
    STATUS_AVAILABLE: "RECIPE_REQUIRED",
    STATUS_UNKNOWN_MAPPING: "RECIPE_REQUIRED",
    STATUS_ALREADY_SATISFIED: "RECIPE_ALREADY_HAVE",
    STATUS_NOT_AVAILABLE: "RECIPE_NOT_AVAILABLE",
    STATUS_OPTIONAL: "RECIPE_OPTIONAL",
}


def _quantity_json(quantity: ParsedQuantity | None) -> dict | None:
    """V2.30f (Section Phase 1) - JSON-safe {value, unit} for a real
    numeric quantity, None otherwise. Never includes source_reference or
    any other editorial metadata (Section 47 of V2.30c)."""
    if quantity is None or not quantity.is_numeric:
        return None
    return {"value": quantity.quantity, "unit": quantity.unit}


def summarize_plan(plan: RecipeShoppingPlan) -> dict:
    """Section 82/94/96/136 - the one JSON-safe shape app.main's /chat
    response exposes for a RecipeShoppingPlan. Grouped by section
    (RECIPE_REQUIRED/RECIPE_OPTIONAL/RECIPE_ALREADY_HAVE/RECIPE_NOT_AVAILABLE)
    so the client can render "shop the recipe" without re-deriving status
    logic (Section 82). Structured facts only - no customer-facing prose
    (Section 77 - that's app.answer_composer's job).

    V2.30f (Customer-Facing Quantity Exposure, Phase 1) - additionally
    exposes `quantity`/`package_count` per ingredient and `base_servings`
    at the top level: the same V2.30c/e-computed values that already
    existed on PlanIngredient/RecipeShoppingPlan, now JSON-visible for
    the first time. Both stay null for any non-grounded ingredient
    exactly as before - this is purely additive, no existing key removed
    or renamed. Phase 1 is JSON-only: no answer_composer/widget change,
    so this has no visible effect on today's customer-facing text yet."""
    sections: dict[str, list[dict]] = {
        "RECIPE_REQUIRED": [],
        "RECIPE_OPTIONAL": [],
        "RECIPE_ALREADY_HAVE": [],
        "RECIPE_NOT_AVAILABLE": [],
    }
    for ingredient in plan.ingredients:
        section = _SECTION_BY_STATUS.get(ingredient.status, "RECIPE_REQUIRED")
        sections[section].append({
            "ingredient_concept_id": ingredient.ingredient_concept_id,
            "raw_text": ingredient.raw_text,
            "role": ingredient.role,
            "requirement": ingredient.requirement,
            "status": ingredient.status,
            "selected_product_id": ingredient.selected_product_id,
            "candidate_product_ids": list(ingredient.candidate_product_ids),
            "confidence": ingredient.confidence,
            "quantity": _quantity_json(ingredient.quantity),
            "package_count": ingredient.package_count,
        })
    for raw_text in plan.not_available_ingredients:
        sections["RECIPE_NOT_AVAILABLE"].append({
            "ingredient_concept_id": None,
            "raw_text": raw_text,
            "role": None,
            "requirement": "REQUIRED",
            "status": STATUS_NOT_AVAILABLE,
            "selected_product_id": None,
            "candidate_product_ids": [],
            "confidence": "UNKNOWN",
            "quantity": None,
            "package_count": None,
        })
    return {
        "dish_id": plan.dish_id,
        "dish_title": plan.dish_title,
        "recipe_id": plan.recipe_id,
        "requested_servings": plan.requested_servings,
        "base_servings": plan.base_servings,
        "sections": sections,
        "coverage": {
            "ingredient_mapping_coverage": round(plan.ingredient_mapping_coverage, 3),
            "required_ingredient_mapping_coverage": round(plan.required_ingredient_mapping_coverage, 3),
            "catalog_product_coverage": round(plan.catalog_product_coverage, 3),
            "recipe_shopping_coverage": round(plan.recipe_shopping_coverage, 3),
        },
        "missing_required_count": plan.missing_required_count,
        "optional_count": plan.optional_count,
    }


def basket_concept_ids(
    graph: RecipeGraphIndex,
    products: list[Product],
    taxonomy_index: dict[str, ProductTaxonomy],
    normalized_index: dict[str, NormalizedProduct],
    basket_product_ids: frozenset[str],
) -> frozenset[str]:
    """Section 48/53 reverse mapping: basket SKUs -> ingredient concepts,
    used by app.cross_sell to know what's already satisfied (Section 56).
    Cheap membership scan over the (small) concept table - no per-request
    catalog scan (Section 87)."""
    satisfied: set[str] = set()
    for concept_id in graph.ingredient_concepts:
        resolution = resolve_ingredient_products(graph, concept_id, products, taxonomy_index, normalized_index)
        if basket_product_ids & set(resolution.matching_product_ids):
            satisfied.add(concept_id)
    return frozenset(satisfied)


# ---------------------------------------------------------------------------
# V2.9 - recipe conversation continuity (Section 16/17/18/53). Owns WHICH
# recipe is active and how a follow-up question about it resolves;
# app.recipe_graph/app.recipe_shopping's own ingredient/plan semantics
# (Section 39) are reused as-is, never duplicated.
# ---------------------------------------------------------------------------

_STOPWORDS_FOR_RECIPE_MATCH = frozenset({
    "ake", "aky", "aka", "aku", "a", "co", "ten", "ta", "to", "mate", "mas",
    "este", "aj", "na", "do", "s", "so", "z", "zo", "je", "su",
})

# Words that name a whole grocery CATEGORY rather than a specific
# ingredient - too generic to safely identify one of the active recipe's
# ~5 ingredients on their own. Without this, "kikkoman sojova omacka 1000
# ml" (a specific, unrelated branded product search) matched Pad Thai's
# fish_sauce purely because "omacka" ("sauce") is shared with "rybacia
# omacka" - a real regression caught by the V2.8 regression suite
# (tests/test_recipe_shopping.py::test_context_switch_away_from_recipe_does_not_leak_plan).
# Stripped from BOTH sides before scoring, so a message still matches via
# any more specific word it shares with the concept (e.g. "rybacia").
_GENERIC_CATEGORY_WORDS = frozenset({
    "omacka", "omacky", "omacku", "omackou", "pasta", "pasty", "pastu",
    "korenie", "korenia", "olej", "oleja", "muka", "muky",
})


def _strip_generic_category_words(tokens: set[str]) -> set[str]:
    return {t for t in tokens if t not in _GENERIC_CATEGORY_WORDS}


_MIN_STEM_LENGTH = 4  # shared-prefix length treated as "same word" across Slovak noun case endings


def _stem_overlap(message_tokens: set[str], concept_tokens: set[str]) -> int:
    """Slovak noun case endings vary ("rybacia omáčka" nominative vs "a
    rybaciu omáčku?" accusative) and app.search.raw_tokens does not stem -
    a shared-prefix check of >= _MIN_STEM_LENGTH chars is a cheap,
    deterministic stand-in for real morphological analysis, scoped to a
    small (~5-concept) candidate set so a coincidental short prefix match
    can only ever pick among THIS recipe's own ingredients (Section 47 -
    deterministic first, no LLM needed for this)."""
    count = 0
    for m_token in message_tokens:
        for c_token in concept_tokens:
            prefix_len = min(len(m_token), len(c_token), _MIN_STEM_LENGTH)
            if prefix_len >= _MIN_STEM_LENGTH and m_token[:prefix_len] == c_token[:prefix_len]:
                count += 1
                break
    return count


def _match_recipe_ingredient_by_tokens(message: str, graph: RecipeGraphIndex, recipe_concept_ids: set[str]) -> str | None:
    from app.search import raw_tokens
    message_tokens = _strip_generic_category_words(raw_tokens(message) - _STOPWORDS_FOR_RECIPE_MATCH)
    if not message_tokens:
        return None
    best_concept_id: str | None = None
    best_score = 0
    for concept_id in recipe_concept_ids:
        concept = graph.ingredient_concepts.get(concept_id)
        if concept is None:
            continue
        concept_tokens: set[str] = set()
        for alias in concept.aliases:
            concept_tokens |= raw_tokens(alias)
        concept_tokens |= raw_tokens(concept.display_name)
        concept_tokens = _strip_generic_category_words(concept_tokens)
        score = _stem_overlap(message_tokens, concept_tokens)
        if score > best_score:
            best_score = score
            best_concept_id = concept_id
    return best_concept_id if best_score > 0 else None


RECIPE_FOLLOWUP_INGREDIENT = "ingredient_candidates"
RECIPE_FOLLOWUP_SELECTED = "selected"
RECIPE_FOLLOWUP_CLARIFICATION = "clarification_needed"
RECIPE_FOLLOWUP_PLAN_UPDATE = "plan_update"


@dataclass(frozen=True)
class RecipeFollowupResult:
    kind: str
    dish_id: str
    plan: RecipeShoppingPlan | None = None
    concept_id: str | None = None
    candidate_product_ids: tuple[str, ...] = ()
    selected_product_id: str | None = None


def resolve_recipe_followup(
    message: str,
    memory: dict,
    graph: RecipeGraphIndex,
    products: list[Product],
    taxonomy_index: dict[str, ProductTaxonomy],
    normalized_index: dict[str, NormalizedProduct],
) -> RecipeFollowupResult | None:
    """Section 16/17/18/53 - resolves a follow-up turn against the ACTIVE
    recipe tracked in session state, without re-detecting the dish from
    scratch (Section 39 - V2.9 owns continuity, V2.8 owns recipe
    semantics). Returns None when the message does not read as a
    continuation of the active recipe at all - the caller then treats it
    as a hard switch (Section 27) and clears the active recipe."""
    active_recipe_id, servings = get_active_recipe(memory)
    if not active_recipe_id or active_recipe_id not in graph.dishes_by_id:
        return None

    signals = TurnSignals(message, memory)
    selected = frozenset(get_selected_ingredient_products(memory).values())

    requested_servings = extract_requested_servings_lenient(message)
    if requested_servings:
        set_recipe_servings(memory, requested_servings)
        servings = requested_servings

    # Ordinal reference against whatever ingredient's candidates were most
    # recently shown ("aké rezance?" -> "tie druhé") - Section 11/53.
    last_concept_id = get_last_recipe_ingredient_concept(memory)
    if signals.ordinal_product_id and last_concept_id:
        mark_ingredient_selected(memory, last_concept_id, signals.ordinal_product_id)
        plan = build_recipe_shopping_plan(
            graph, active_recipe_id, products, taxonomy_index, normalized_index,
            servings=servings, basket_product_ids=selected | {signals.ordinal_product_id},
        )
        return RecipeFollowupResult(
            kind=RECIPE_FOLLOWUP_SELECTED, dish_id=active_recipe_id, plan=plan,
            concept_id=last_concept_id, selected_product_id=signals.ordinal_product_id,
        )
    if signals.ordinal_needs_clarification:
        return RecipeFollowupResult(kind=RECIPE_FOLLOWUP_CLARIFICATION, dish_id=active_recipe_id)

    # Explicit ingredient mention ("a rybaciu omáčku?" / "aké rezance?") -
    # must belong to THIS recipe's own ingredient list, not just any known
    # concept (Section 18 - never introduces an unrelated role). Matched by
    # token overlap against the recipe's own (small, ~5) ingredient
    # concepts rather than the graph-wide alias index: a short follow-up
    # ("aké rezance?") often shares only one word with the full curated
    # display name ("ryžové rezance") or required-term ("rezance"), so a
    # full-phrase substring match against the whole alias index is too
    # strict here - restricting the candidate set to this recipe first
    # keeps that looser token match safe (Section 18/141 - can only ever
    # resolve to an ingredient this exact recipe actually calls for).
    recipe_concept_ids = {ing.ingredient_concept_id for ing in graph.recipe_ingredients_by_dish[active_recipe_id]}
    mentioned_concept_id = _match_recipe_ingredient_by_tokens(message, graph, recipe_concept_ids)
    if mentioned_concept_id and mentioned_concept_id in recipe_concept_ids:
        resolution = resolve_ingredient_products(graph, mentioned_concept_id, products, taxonomy_index, normalized_index)
        candidates = list(resolution.matching_product_ids)
        if signals.price_direction and candidates:
            products_by_id = {p.id: p for p in products}
            ranked = rank_by_price_direction([products_by_id[pid] for pid in candidates if pid in products_by_id], signals.price_direction)
            candidates = [p.id for p in ranked]
        set_last_recipe_ingredient_concept(memory, mentioned_concept_id)
        track_presentation(memory, candidates)
        return RecipeFollowupResult(
            kind=RECIPE_FOLLOWUP_INGREDIENT, dish_id=active_recipe_id,
            concept_id=mentioned_concept_id, candidate_product_ids=tuple(candidates),
        )

    # Price refinement on the ingredient just discussed, with no new
    # concept named ("niečo lacnejšie" right after "aké rezance?").
    if signals.price_direction and last_concept_id:
        resolution = resolve_ingredient_products(graph, last_concept_id, products, taxonomy_index, normalized_index)
        products_by_id = {p.id: p for p in products}
        ranked = rank_by_price_direction(
            [products_by_id[pid] for pid in resolution.matching_product_ids if pid in products_by_id],
            signals.price_direction,
        )
        candidates = [p.id for p in ranked]
        track_presentation(memory, candidates)
        return RecipeFollowupResult(
            kind=RECIPE_FOLLOWUP_INGREDIENT, dish_id=active_recipe_id,
            concept_id=last_concept_id, candidate_product_ids=tuple(candidates),
        )

    # Generic continuation question ("čo ešte potrebujem?") or a servings
    # change alone - rebuild the plan, preserving selected roles (Section 17/18).
    if signals.is_recipe_followup or requested_servings:
        plan = build_recipe_shopping_plan(
            graph, active_recipe_id, products, taxonomy_index, normalized_index,
            servings=servings, basket_product_ids=selected,
        )
        return RecipeFollowupResult(kind=RECIPE_FOLLOWUP_PLAN_UPDATE, dish_id=active_recipe_id, plan=plan)

    return None


def quantity_suffix(ingredient: PlanIngredient, lang: str = "sk") -> str:
    """V2.30g/h/i (Customer-Facing Quantity Exposure, Phases 2/3/4) -
    " (750 g)" for a grounded, numeric quantity (V2.30c/e), "" otherwise.
    Units are shown exactly as stored (g/ml/kg/l or a culinary
    abbreviation like "PL") - never translated or converted.

    V2.30i - when selected_package_count is also known (computed against
    selected_product_id's OWN package, never the best-fit package_count,
    which can legitimately name a different product - see
    best_fit_package_count()'s docstring), appends it inside the same
    parens, e.g. " (750 g, 2 balíčky)" / " (750 g, 2 packs)". Omitted
    whenever selected_package_count is None (no safe, structured package
    size on the recommended product), same fail-closed posture as the
    quantity itself.

    Public (no leading underscore) because app.main's primary-turn answer
    (V2.30h) reuses it too, not just this module's own follow-up
    composer."""
    quantity = ingredient.quantity
    if quantity is None or not quantity.is_numeric:
        return ""
    text = f"{quantity.quantity:g} {quantity.unit}"
    count = ingredient.selected_package_count
    if count is not None:
        word = "packs" if lang == "en" else "balíčky"
        text += f", {count} {word}"
    return f" ({text})"


def compose_recipe_followup_answer(
    result: RecipeFollowupResult,
    graph: RecipeGraphIndex,
    products_by_id: dict[str, Product],
    lang: str = "sk",
) -> str:
    """Section 77/78 - deterministic template, no LLM (matches
    app.answer_composer's discipline). Consumes only structured facts
    already decided by resolve_recipe_followup(); never picks a mapping
    itself."""
    dish = graph.dishes_by_id.get(result.dish_id)
    dish_title = dish.title if dish else result.dish_id

    if result.kind == RECIPE_FOLLOWUP_CLARIFICATION:
        if lang == "en":
            return "Sorry, which one do you mean? I don't have a recent list to refer to."
        return "Prepáčte, ktorý presne máte na mysli? Naposledy som Vám nič nezobrazila, na čo by som mohla odkázať."

    if result.kind == RECIPE_FOLLOWUP_INGREDIENT:
        concept = graph.ingredient_concepts.get(result.concept_id)
        ingredient_label = concept.display_name if concept else result.concept_id
        if lang == "en":
            return f"Here are the options for {ingredient_label} for {dish_title}:"
        return f"Tu sú možnosti na {ingredient_label} pre {dish_title}:"

    if result.kind == RECIPE_FOLLOWUP_SELECTED:
        product = products_by_id.get(result.selected_product_id)
        title = product.title if product else result.selected_product_id
        if lang == "en":
            return f"Added {title} to your {dish_title} shopping list."
        return f"Pridala som {title} do vášho nákupného zoznamu na {dish_title}."

    if result.kind == RECIPE_FOLLOWUP_PLAN_UPDATE and result.plan is not None:
        remaining = [ing for ing in result.plan.ingredients if ing.status == STATUS_AVAILABLE]
        satisfied = [ing for ing in result.plan.ingredients if ing.status == STATUS_ALREADY_SATISFIED]
        servings_note = f" pre {result.plan.requested_servings} porcií" if result.plan.requested_servings else ""
        if lang == "en":
            if not remaining:
                return f"You already have everything needed for {dish_title}{servings_note}."
            return f"For {dish_title}{servings_note} you still need: " + ", ".join(
                graph.ingredient_concepts[i.ingredient_concept_id].display_name + quantity_suffix(i, lang) for i in remaining
            ) + "."
        if not remaining:
            return f"Na {dish_title}{servings_note} už máte všetko potrebné." + (
                f" Už vybraté: {', '.join(graph.ingredient_concepts[i.ingredient_concept_id].display_name for i in satisfied)}." if satisfied else ""
            )
        return f"Na {dish_title}{servings_note} ešte potrebujete: " + ", ".join(
            graph.ingredient_concepts[i.ingredient_concept_id].display_name + quantity_suffix(i, lang) for i in remaining
        ) + "."

    return "" if lang == "en" else ""


# ---------------------------------------------------------------------------
# V2.29c - special-3 recipe-shopping DATA PORT ONLY (docs/none yet - see
# tests/test_recipe_shopping_special3_v2_29c.py for the full parity
# evidence). Ported from app.main's sushi_shopping_core_products()/
# tom_yum_shopping_core_products()/kimchi_ramen_shopping_core_products()
# verbatim, in the exact (query, required_terms, excluded_terms) tuple
# shape app.main.RECIPE_SHOPPING_CORE_QUERIES already uses for its other
# 47 dishes - so the SAME generic app.main.recipe_core_product_candidates()
# scorer can consume these without any new field or matching mechanism.
#
# V2.29d update: now MERGED into app.main.RECIPE_SHOPPING_CORE_QUERIES
# (`RECIPE_SHOPPING_CORE_QUERIES = {**RECIPE_SHOPPING_CORE_QUERIES,
# **_SPECIAL3_SHOPPING_DEFINITIONS}` right after the literal dict in
# app/main.py) as part of the Special-3 routing flip - that dict is live
# production data read by app.cross_sell's RECIPE_ROLE_INDEX,
# app.basket_completion, and app.recipe_graph's dishes_by_id, all of
# which now see sushi/tom_yum/kimchi_ramen exactly like the other 47
# dishes. This dict itself is unchanged by that sprint (still the sole
# source of truth for the three ported definitions below); only its
# consumer wiring changed.
#
# V2.29e update: sushi_shopping_core_products()/tom_yum_shopping_core_
# products()/kimchi_ramen_shopping_core_products() (the legacy functions
# referenced below as the historical source of this data) are now
# deleted from app/main.py - this dict was already the sole data owner
# as of V2.29d, so their retirement changes nothing here. Retained as
# "SPECIAL3_SHOPPING_DEFINITIONS" rather than inlined into
# app.main.RECIPE_SHOPPING_CORE_QUERIES's literal: real, ongoing value
# (not migration-only indirection) in keeping these three dishes'
# definitions, and the precision/parity rationale below, physically
# next to build_recipe_shopping_plan() rather than forcing every future
# edit through app/main.py's much larger dict literal.
#
# Sushi-rice precision guard (V2.29b's one identified bespoke heuristic:
# legacy requires the title to contain "ryza" AND ("sushi" OR "susi") as a
# token): proven empirically redundant with plain AND-required_terms on
# the current catalog, not reproduced via any new OR-capable field.
# Every real Slovak-catalog sushi-rice product title uses "Suši" (normalize()
# folds "š"->"s", giving the token "susi") - the English "sushi" spelling
# appears on exactly 22 catalog products, none of which are rice (sushi
# boxes/knives/plate sets only). required_terms=("ryza", "susi") therefore
# selects the identical 12-product candidate set the legacy OR-guard
# selects on the current catalog snapshot (verified directly against
# data/products.json - see the dedicated parity test). No app.main change,
# no new dataclass field, no required_any_terms mechanism needed.
#
# NOT ported (out of scope - a presentation-padding behavior of the legacy
# functions' own calling convention, with no equivalent concept in the
# generic per-ingredient-candidate model): the existing_matches fallback-
# fill step every legacy function runs when its curated queries don't
# reach `limit`, including tom_yum's bespoke fallback exclusion of
# "sojova omacka"/"sriracha" titles and kimchi_ramen's bespoke fallback
# exclusion of kimchi+instant/ramen/ramyun/rezance/polievk titles. Those
# two exclusions only ever apply to the FILLER step (already-found
# unrelated matches padded on at the end), never to the curated ingredient
# queries themselves - recipe_shopping_core_products() (the existing
# generic function) has an unfiltered existing_matches fallback-fill of
# its own already, identical in shape to the 44 other dishes' behavior,
# so special-3 inherits that same, already-production-proven fallback
# once migrated - no new fallback-exclusion mechanism is being proposed.
SPECIAL3_SHOPPING_DEFINITIONS: dict[str, list[tuple[str, tuple[str, ...], tuple[str, ...]]]] = {
    # Legacy sushi_shopping_core_products() applies NO required/excluded-term
    # filter at all to 5 of its 6 ingredients (bare query strings, relying
    # solely on cached_search_products()'s own lexical relevance + first-
    # match) - ported here as empty tuples to match that exactly, not
    # invented filters. Only "sushi ryza" carries a real filter in the
    # legacy source (the OR-guard discussed above), ported as
    # required_terms=("ryza", "susi").
    "sushi": [
        ("sushi ryza", ("ryza", "susi"), ()),
        ("ryzovy ocot", (), ()),
        ("wasabi", (), ()),
        ("nori", (), ()),
        ("nakladany zazvor", (), ()),
        ("sojova omacka", (), ()),
    ],
    "tom_yum": [
        ("citronova trava", ("citronova trava",), ()),
        ("galangal", ("galangal",), ()),
        ("kaffirove listy", ("kaffir", "kaffirov"), ("bambus", "kari list", "caj")),
        ("rybacia omacka", ("rybacia omacka",), ()),
        ("kokosove mlieko", ("kokosove mlieko",), ()),
        ("tom yum pasta", ("tom yum", "pasta"), ("arasid", "riasy", "instant", "polievka v kelimku")),
    ],
    "kimchi_ramen": [
        ("ramen rezance", ("ramen",), ()),
        ("kimchi", ("kimchi",), ("instant", "ramen", "ramyun", "rezance", "polievk", "omack")),
        ("gochujang", ("gochujang",), ()),
        ("miso pasta", ("miso",), ()),
        ("sojova omacka", ("sojova omacka",), ()),
        ("dashi", ("dashi",), ()),
        ("wakame", ("wakame",), ()),
        ("nori", ("nori",), ()),
    ],
}
