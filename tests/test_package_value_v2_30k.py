"""
tests/test_package_value_v2_30k.py  -  V2.30k Bulk-Pack Over-Recommendation Fix

Follows V2.30e (best-fit package_count) and V2.30f (the read-only coverage
and package-size quality review). V2.30f measured that package-fit-aware
candidate selection recovers ZERO additional package-count coverage, but
that the product actually recommended for a grounded row could be
wildly mispriced: sushi's two grounded rows recommended a EUR 55.93
20 kg catering sack of rice and a EUR 43.43 20 L drum of vinegar to cover
1200 g / 240 ml - EUR 99.36 for a basket whose cheapest covering
equivalent was EUR 11.77 (8.4x overspend).

app.recipe_shopping.best_value_product_id() fixes that narrowly: for a
row that already has a grounded, convertible, scaled quantity, it picks
the cheapest candidate that actually covers the requirement, choosing
only among the candidates already resolved for that ingredient. Rows
without a grounded quantity - every non-pilot dish, and every
culinary/count-unit row - keep plain first-match selection untouched.

Covers: synthetic unit tests for the cost/tie-break rule itself (so they
don't drift with catalog or price edits), the real pilot-dish effect, the
containment guarantees, and that selected_package_count follows the new
selection while package_count (best-fit) stays independent.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("RATE_LIMIT_PER_MINUTE", "100000")

import app.main as m  # noqa: E402
from app.ingredients import ParsedQuantity, convert_to_base_unit  # noqa: E402
from app.product_normalizer import PackageSize  # noqa: E402
from app.recipe_graph import resolve_ingredient_products  # noqa: E402
from app.recipe_shopping import (  # noqa: E402
    best_fit_package_count,
    best_value_product_id,
    build_recipe_shopping_plan,
    package_count_for,
)

PILOT_DISHES = ("pad_thai", "tom_kha", "sushi", "tom_yum", "kimchi_ramen")


class _FakeNormalized:
    """Minimal stand-in: best_value_product_id only ever reads
    .package_size off a normalized product."""

    def __init__(self, value, unit):
        self.package_size = (
            PackageSize(raw=f"{value}{unit}", value=value, unit=unit)
            if value is not None
            else PackageSize(raw="unparsed")
        )


def _required(quantity, unit="g"):
    return ParsedQuantity(quantity=quantity, unit=unit, is_numeric=True, raw_text=f"{quantity} {unit}")


def _fixture(spec):
    """spec: {product_id: (package_value, package_unit, price)} ->
    (ordered ids, normalized_index, price_by_id)"""
    ids = list(spec)
    index = {pid: _FakeNormalized(v, u) for pid, (v, u, _) in spec.items()}
    prices = {pid: p for pid, (_, _, p) in spec.items()}
    return ids, index, prices


class TestCostRuleSynthetic:
    def test_picks_lowest_total_cost_not_lowest_unit_price(self):
        # 1000 g required. The 100 g jar is the cheapest single item but
        # needs 10 of them (EUR 10.00); the 1 kg bag costs EUR 4.00 once.
        ids, index, prices = _fixture({
            "cheap_small": (100, "g", 1.00),
            "big_bag": (1000, "g", 4.00),
        })
        assert best_value_product_id(_required(1000), ids, index, prices) == "big_bag"

    def test_picks_lowest_total_cost_not_fewest_packages(self):
        # 1200 g required. A 20 kg sack covers it in ONE package but costs
        # EUR 55.93; two 1 kg bags cost EUR 8.80. This is the real sushi
        # shape that motivated the sprint.
        ids, index, prices = _fixture({
            "bulk_sack": (20000, "g", 55.93),
            "retail_bag": (1000, "g", 4.40),
        })
        assert best_value_product_id(_required(1200), ids, index, prices) == "retail_bag"

    def test_cost_beats_minimum_purchased_amount(self):
        # 1200 ml required. Minimizing AMOUNT bought (what
        # best_fit_package_count does) would pick 3 x 400 ml = exactly
        # 1200 ml for EUR 8.13; minimizing COST picks 2 x 1000 ml, which
        # buys 2000 ml but costs EUR 7.88. The real tom_kha coconut-milk
        # case - the reason this helper ranks on cost, not volume.
        ids, index, prices = _fixture({
            "exact_fit": (400, "ml", 2.71),
            "cheaper_overbuy": (1000, "ml", 3.94),
        })
        assert best_value_product_id(_required(1200, "ml"), ids, index, prices) == "cheaper_overbuy"

    def test_tie_on_cost_breaks_toward_fewer_packages(self):
        # Both total EUR 4.00 for 1000 ml: 1 x 1000 ml vs 4 x 250 ml.
        # Recommending four bottles instead of one for identical money is
        # strictly worse.
        ids, index, prices = _fixture({
            "four_small": (250, "ml", 1.00),
            "one_big": (1000, "ml", 4.00),
        })
        assert best_value_product_id(_required(1000, "ml"), ids, index, prices) == "one_big"

    def test_tie_on_cost_and_count_breaks_toward_less_purchased(self):
        # 400 g required; both cost EUR 2.00 for a single package, but one
        # buys 500 g and the other 5000 g.
        ids, index, prices = _fixture({
            "wasteful": (5000, "g", 2.00),
            "snug": (500, "g", 2.00),
        })
        assert best_value_product_id(_required(400), ids, index, prices) == "snug"

    def test_full_tie_keeps_first_candidate_order(self):
        ids, index, prices = _fixture({
            "first": (500, "g", 2.00),
            "second": (500, "g", 2.00),
        })
        assert best_value_product_id(_required(400), ids, index, prices) == "first"

    def test_kg_and_g_candidates_compare_correctly(self):
        ids, index, prices = _fixture({
            "one_kg": (1, "kg", 3.00),
            "five_hundred_g": (500, "g", 1.40),
        })
        # 1000 g: 1 x 1 kg = EUR 3.00 vs 2 x 500 g = EUR 2.80
        assert best_value_product_id(_required(1000), ids, index, prices) == "five_hundred_g"


class TestFailClosedSynthetic:
    def test_none_when_no_candidate_has_structured_size(self):
        ids, index, prices = _fixture({"unparsed": (None, "", 2.00)})
        assert best_value_product_id(_required(400), ids, index, prices) is None

    def test_none_when_required_unit_is_unconvertible(self):
        # The 12 culinary/count-unit pilot rows take this path.
        ids, index, prices = _fixture({"jar": (500, "g", 2.00)})
        assert best_value_product_id(_required(3, "PL"), ids, index, prices) is None

    def test_none_on_dimension_mismatch(self):
        ids, index, prices = _fixture({"bottle": (500, "ml", 2.00)})
        assert best_value_product_id(_required(400, "g"), ids, index, prices) is None

    def test_candidate_without_price_is_skipped(self):
        ids, index, prices = _fixture({
            "unpriced": (400, "g", None),
            "priced": (1000, "g", 9.00),
        })
        assert best_value_product_id(_required(400), ids, index, prices) == "priced"

    def test_zero_or_negative_price_is_skipped(self):
        ids, index, prices = _fixture({
            "free": (400, "g", 0.0),
            "priced": (1000, "g", 9.00),
        })
        assert best_value_product_id(_required(400), ids, index, prices) == "priced"

    def test_none_when_every_candidate_is_unusable(self):
        ids, index, prices = _fixture({
            "unpriced": (400, "g", None),
            "unparsed": (None, "", 2.00),
        })
        assert best_value_product_id(_required(400), ids, index, prices) is None

    def test_empty_candidate_list_is_none(self):
        assert best_value_product_id(_required(400), [], {}, {}) is None

    def test_unknown_candidate_id_is_skipped_not_fatal(self):
        ids, index, prices = _fixture({"known": (500, "g", 2.00)})
        assert best_value_product_id(_required(400), ["ghost"] + ids, index, prices) == "known"

    def test_never_looks_beyond_the_candidate_ids_given(self):
        # A cheaper product that is NOT a candidate for this ingredient
        # must never be chosen - the helper may not widen the search.
        ids, index, prices = _fixture({
            "candidate": (1000, "g", 9.00),
            "bargain_non_candidate": (1000, "g", 0.50),
        })
        chosen = best_value_product_id(_required(1000), ["candidate"], index, prices)
        assert chosen == "candidate"


def _first_match(concept_id):
    resolution = resolve_ingredient_products(
        m.recipe_graph_index, concept_id, m.products, m.product_taxonomy_index, m.normalized_product_index,
    )
    return resolution.matching_product_ids[0] if resolution.matching_product_ids else None


def _plan(dish_id, servings=6):
    return build_recipe_shopping_plan(
        m.recipe_graph_index, dish_id, m.products, m.product_taxonomy_index, m.normalized_product_index,
        servings=servings,
    )


class TestRealSushiFix:
    def test_sushi_no_longer_recommends_the_bulk_sack_or_drum(self):
        plan = _plan("sushi")
        rice = next(i for i in plan.ingredients if i.ingredient_concept_id == "sushi_rice")
        vinegar = next(i for i in plan.ingredients if i.ingredient_concept_id == "rice_vinegar")
        # first-match still resolves the bulk products; selection no longer keeps them
        assert _first_match("sushi_rice") == "FL_1081"
        assert _first_match("rice_vinegar") == "FL_1346"
        assert rice.selected_product_id != "FL_1081"
        assert vinegar.selected_product_id != "FL_1346"

    def test_sushi_grounded_basket_is_dramatically_cheaper(self):
        plan = _plan("sushi")
        prices = {product.id: product.effective_price for product in m.products}
        total = 0.0
        for ing in plan.ingredients:
            if ing.selected_package_count is None:
                continue
            total += prices[ing.selected_product_id] * ing.selected_package_count
        # EUR 99.36 before V2.30k (FL_1081 55.93 + FL_1346 43.43)
        assert total < 25.0, f"sushi grounded rows still cost EUR {total:.2f}"

    def test_still_covers_the_requirement(self):
        # Cheap must never mean "not enough" - the chosen package count
        # must actually cover the scaled quantity.
        for servings in (1, 2, 6, 12, 20):
            plan = _plan("sushi", servings)
            for ing in plan.ingredients:
                if ing.selected_package_count is None:
                    continue
                normalized = m.normalized_product_index[ing.selected_product_id]
                size = normalized.package_size
                bought = convert_to_base_unit(size.value * ing.selected_package_count, size.unit)
                needed = convert_to_base_unit(ing.quantity.quantity, ing.quantity.unit)
                assert bought is not None and needed is not None
                assert bought[1] == needed[1]
                assert bought[0] >= needed[0], (
                    f"{ing.ingredient_concept_id} at {servings} servings: "
                    f"bought {bought[0]}{bought[1]} < needed {needed[0]}{needed[1]}"
                )

    def test_selected_package_count_follows_the_new_selection(self):
        plan = _plan("sushi")
        for ing in plan.ingredients:
            if ing.selected_package_count is None:
                continue
            normalized = m.normalized_product_index[ing.selected_product_id]
            assert ing.selected_package_count == package_count_for(ing.quantity, normalized)

    def test_best_fit_package_count_remains_independent(self):
        # package_count is still V2.30e's volume-minimizing number across
        # all candidates, computed independently of which product is now
        # recommended - V2.30k did not collapse the two.
        plan = _plan("sushi")
        for ing in plan.ingredients:
            if ing.quantity is None:
                continue
            candidates = [
                m.normalized_product_index[pid]
                for pid in ing.candidate_product_ids
                if pid in m.normalized_product_index
            ]
            assert ing.package_count == best_fit_package_count(ing.quantity, candidates)


class TestContainment:
    @pytest.mark.parametrize("dish_id", PILOT_DISHES)
    def test_ungrounded_rows_keep_first_match(self, dish_id):
        for ing in _plan(dish_id).ingredients:
            if ing.quantity is not None:
                continue
            assert ing.selected_product_id == _first_match(ing.ingredient_concept_id)

    @pytest.mark.parametrize("dish_id", PILOT_DISHES)
    def test_culinary_unit_rows_keep_first_match(self, dish_id):
        # A grounded row whose unit is culinary/count (PL, lyzica, list,
        # porcia, ...) has no convertible quantity, so selection must not
        # move for it either.
        for ing in _plan(dish_id).ingredients:
            if ing.package_count is not None:
                continue
            assert ing.selected_product_id == _first_match(ing.ingredient_concept_id)

    @pytest.mark.parametrize("dish_id", ["kung_pao", "pho", "ramen"])
    def test_non_pilot_dishes_completely_unaffected(self, dish_id):
        plan = _plan(dish_id)
        if plan is None:
            pytest.skip(f"{dish_id} not in recipe graph")
        for ing in plan.ingredients:
            assert ing.quantity is None
            assert ing.selected_product_id == _first_match(ing.ingredient_concept_id)

    def test_tom_yum_entirely_unchanged(self):
        # All 4 of tom_yum's approved rows are culinary-unit, so this dish
        # must be byte-identical to pre-V2.30k behaviour.
        for ing in _plan("tom_yum").ingredients:
            assert ing.selected_product_id == _first_match(ing.ingredient_concept_id)

    @pytest.mark.parametrize("dish_id", PILOT_DISHES)
    def test_selection_is_always_one_of_the_resolved_candidates(self, dish_id):
        for ing in _plan(dish_id).ingredients:
            if ing.selected_product_id is None:
                continue
            assert ing.selected_product_id in ing.candidate_product_ids

    @pytest.mark.parametrize("dish_id", PILOT_DISHES)
    def test_quantity_and_status_untouched_by_selection_change(self, dish_id):
        # V2.30k must not alter scaled quantities or availability status.
        plan = _plan(dish_id)
        for ing in plan.ingredients:
            resolution = resolve_ingredient_products(
                m.recipe_graph_index, ing.ingredient_concept_id, m.products,
                m.product_taxonomy_index, m.normalized_product_index,
            )
            assert ing.candidate_product_ids == resolution.matching_product_ids

    def test_selection_is_deterministic_across_rebuilds(self):
        first = [(i.ingredient_concept_id, i.selected_product_id) for i in _plan("sushi").ingredients]
        second = [(i.ingredient_concept_id, i.selected_product_id) for i in _plan("sushi").ingredients]
        assert first == second
