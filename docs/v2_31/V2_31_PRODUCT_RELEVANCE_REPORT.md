# V2.31d — Product & Ingredient Relevance Report

Status: **PARTIAL — implemented in shadow mode, enforcement deliberately
withheld pending evidence.**

This is the most important honesty statement in the release. The gate
works, it is tested, and it is **not** filtering customer results — and
the reason is measurement, not caution.

---

## 1. V2.30m was never implemented

Section 23 asks to verify the status of *"V2.30m — Ingredient Resolution
Relevance Gate"* and preserve it if already correct.

```
grep -rn "2\.30m|2_30m|relevance_gate|Relevance Gate" --include=*.py --include=*.md .
-> 0 matches
```

No module, no test, no document. V2.31d is therefore a **first
implementation**, not a preservation.

## 2. The measured defect

A real customer asked *"Mate koji ryzu?"* — do you have koji rice, the
fermented-rice ingredient used for miso, amazake and shio koji. Against
this exact code:

```
intent    = product_search
workflow  = CATEGORY_BROWSE   (answer_strategy GROUPED_DISCOVERY)
answer    = "Máme 78 produktov v 5 kategóriách. Tu sú tie najväčšie:
             - Basmati ryža (20) - Ryža (19) - Jazmínová ryža (14) ..."
products  = Basmati ryža Premium INDIA GATE 1 kg
            Restovaná ryža s bazalkou — Pad Ka Prao LOBO 322g
            Jazmínová ryža FOODLAND 18 kg
            ...
```

Not one of them is koji rice. None contains the word "koji" at all.

Token frequency over the catalog explains it exactly:

| Token | Products containing it | Share |
|---|---:|---:|
| `koji` | 3 of 2140 | 0.14 % |
| `ryza` | 299 of 2140 | 13.97 % |

Retrieval matched the generic category noun and silently dropped the token
that carried the request. The customer was shown confident,
well-formatted, wrong products.

Catalog evidence for the related audit cases:

| Term | Title+description hits | Reading |
|---|---:|---|
| `kansui` | **0** | genuine missing-product demand |
| `koji` | 7 substring / 3 tokenised, of which exactly one is koji-related (*Miso pasta Hikari Enjuku Koji Mutenka 375g*) | **no koji rice exists** |
| `teriyaki` | 19 | many teriyaki sauces exist |
| `lee kum kee` | 37 | brand well represented |
| `teriyaki` ∩ `lee kum kee` | **0** | the exact Q18 product is absent **from the fixture** |
| `pescatar` | 0 | no pescatarian dietary tag |

## 3. The gate

`app/relevance_gate.py`. The rule: if a query carries a **rare,
identity-bearing** token and **not one** returned product contains it,
while the products matched only a **generic** category noun, the result
set does not answer the question.

Rare and generic are **measured**, not listed: document frequency over the
live catalog, so the bands adapt as the assortment changes.

| Band | Threshold | Examples |
|---|---|---|
| identity candidate | df ≤ 5 | koji (3), kansui (0), edamame (3) |
| neither band | 5 < df < 150 | wasabi (18), basmati (21) — gate stays silent |
| generic anchor | df ≥ 150 | ryza (299), omacka (347), rezance (209) |

Five conditions must all hold to fire, and **every one of them was added
because the gate caused a specific, named regression**:

| Guard | The regression that produced it |
|---|---|
| Query ≤ 3 content words | gated `Namiesto ryzoveho octu mozem pouzit co?`, `Neviem si vybrat medzi ryzovym octom…`, `Nechcem sriracha omacku, ukaz mi ine pikantne omacky.` — three `tests/test_core.py` cases |
| Measurements excluded (`5kg`, `368`, `1,5l`) | gated `jazminova ryza 5kg` — `eval/golden/rice.json::rice_jasmine_002`, whose whole point is "package size must not change family eligibility" |
| Identity token ≥ 4 chars + function-word stems | gated `aku ryzu?` — the **critical** conversation case `conv_sushi_matrix_001`, turn 2 |
| Purpose phrases excluded, but not a sentence-initial preposition | `na tom kha gai` must not gate; and English `do you have koji rice` must still be able to, because `do` is also the Slovak preposition "into" |
| Category synonyms excluded | `noodles` is rare in a Slovak catalog but expands to the generic `rezance`, so it was being read as a product identity |

The function-word vocabulary is stem-prefix matched, not exact: Slovak
declension changes endings while the stem stays put, and an exact-form
list leaked `aku`, then `kupit`, then `octom`, then `dobru` — four
separate regressions, each caught by a different test. One stem `dobr`
covers six forms.

### Two data-derived alternatives, measured and rejected

Before falling back to a curated stem list, two automatic approaches were
tried:

1. **Prose frequency** over `data/knowledge.json` (644 FAQ/magazine/recipe
   documents), on the theory that language words are common in prose and
   rare in titles. It does not discriminate: `namiesto`, `neviem` and
   `nechcem` all score **0**, identically to `kansui`.
2. **Question frequency** over the 11 627 customer questions in
   `tests/*.jsonl`. This surfaces the verbs correctly — but it also
   surfaces genuine ingredient names (gochujang, tamari, mirin, onigiri,
   yakisoba, soju), so it cannot be applied unfiltered.

The stem list was therefore **seeded** from that 11 627-question corpus and
curated to language words only, in the same bounded-marker-list style this
codebase already uses for `FAQ_INTENT_MARKERS` and `_EXCLUSION_MARKERS`.
`tests/test_relevance_gate_v2_31d.py` re-validates it against the corpus.

### Why a generous list is the safe direction

The two error directions are not symmetric. A word wrongly listed as a
function word only makes the gate **stay silent** — baseline behaviour,
nothing lost. A word wrongly treated as an identity **deletes a correct
answer**. Every false positive this module produced came from the second
direction, so the list errs toward silence.

## 4. Why enforcement is withheld

With all five guards in place, the gate was validated against **all
11 627 customer questions** in `tests/*.jsonl`. 2 881 fall inside the
lookup scope. Exactly **14 distinct tokens** could ever gate:

| Token | Occurrences | Example | Verdict |
|---|---:|---|---|
| `paper` | 23 | `máte rice paper?` | **FALSE POSITIVE** — rice paper exists as *ryžový papier* |
| `skladom` | 14 | `sushi ryža skladom` | not a product word |
| `ahoj` | 10 | `ahoj, hľadám sushi ryža` | not a product word |
| `marketing` | 8 | `Nechcem marketing, máte sushi ryža?` | not a product word |
| `cenu` | 6 | `ukáž mi rice paper za dobrú cenu` | not a product word |
| `vegan` | 5 | `je sushi ryža vegan?` | dietary, not identity |
| `zopakuj` | 4 | `zopakuj odporucanie sushi ryza` | not a product word |
| `sushy` | 3 | `máte sushy ryza?` | **FALSE POSITIVE** — misspelling of sushi |
| `fish` | 3 | `máte fish sauce?` | **FALSE POSITIVE** — exists as *rybacia omáčka* |
| `rybie` | 2 | `Čo je Rybie omáčky?` | **FALSE POSITIVE** — exists as *rybacia* |
| `clanok` | 1 | `máte článok o Sójová omáčka?` | not a product word |
| `vybavit`, `letenku` | 1 | `Viete mi vybaviť letenku do Japonska?` | out of domain |
| `tamary` | 1 | `Chcem tamary namiesto sojovej omacky.` | **FALSE POSITIVE** — misspelling of tamari |

Five of the fourteen are cases where **the product exists** and the
customer simply spelled it differently or in another language. Verified
directly:

```
"mate fish sauce?"   -> Rybacia omáčka SQUID BRAND, Rybacia omáčka ...
"mate rice paper?"   -> Ryžový papier na čerstvé jarné závitky, ...
```

Enforcing would delete correct answers for exactly the customers that
Foodland's typo-tolerant search and seven-language storefront exist to
serve. That is the **opposite** of the defect being fixed.

Narrowing the rule until those are safe — requiring the identity token to
be entirely absent from the catalog — also removes the motivating case,
because `koji` *does* appear in three products; it is only *koji rice*
that does not exist. The valuable version is unsafe and the safe version
is inert.

Independently, wiring the gate to enforce produced **30 failures** across
`tests/test_shopping_list_budget_interaction_v2_27j.py`,
`tests/test_structured_path_price_filter_v2_27h.py`,
`tests/test_store_location_canonical_v2_15d_3.py` and others.

## 5. The decision: shadow mode

The gate ships with `RELEVANCE_GATE_MODE=shadow` (the default). It
evaluates every plain product-search turn, records what it *would* have
done to `relevance_gate_shadow.jsonl`, and changes **nothing** the
customer sees.

This is this codebase's own established pattern for a classifier whose
precision is not yet proven on real traffic:

* **V2 catalog-first taxonomy, Stage A** — `log_taxonomy_shadow()` logs
  the rice-family classification "for later comparison against legacy
  routing; does not affect routing, products, or answer text in any way".
* **V2.11 ranking shadow** — `app/ranking_shadow.py` compares a candidate
  ranking profile without any customer ever seeing its output.

`RELEVANCE_GATE_MODE` is recorded on every observation so an operator
can see which mode produced a row, but **there is deliberately no
enforcement code path**. Shipping an untested switch that claims one
would be worse than having none; turning enforcement on is a follow-up
that needs the shadow evidence and the alias-resolution step below.

### Recommended path to enforcement

1. Run shadow mode in production for a period that collects a meaningful
   number of observations.
2. Review `relevance_gate_shadow.jsonl` — every row carries the
   PII-redacted question, the identity tokens and how many products were
   visible.
3. For each distinct identity token, classify it: genuinely absent
   ingredient, misspelling, or cross-language name.
4. Add a spelling/alias resolution step before gating — reuse
   `app.search.fuzzy_hits` and `data/synonyms.json` rather than inventing
   a second matcher — so a near-miss of a known catalog token is treated
   as a spelling variant, never as an unknown identity.
5. Only then consider `enforce`, and only with the golden/conversation
   gates green.

## 6. What is already correct and was NOT changed

Section 24 also names *"wasabi ingredient versus wasabi-flavoured
snacks"*. Verified working:

```
"wasabi pasta" -> Wasabi omáčka S&B 170g
                  Wasabi pasta v tube S&B 90g
                  Wasabi prášok S&B 30g
```

Ingredient forms rank ahead of wasabi crackers and wasabi peanuts. This is
a ranking outcome the existing engine already produces; the gate neither
improves nor touches it. It is now locked by
`TestFlavourVersusIngredientIsAlreadyCorrect` so a future ranking change
cannot silently break it.

## 7. Section 26 recommendation order — verified, not rebuilt

| Step | Owner in this codebase |
|---|---|
| 1. Understand intent | routing cascade + `app/workflow_resolver.py` |
| 2. Retrieve candidates | `app/structured_search.py` |
| 3. Validate semantic relevance | taxonomy family/subfamily eligibility |
| 4. Validate culinary suitability | `app/use_case_advice.py`, `app/recipe_graph.py` |
| 5. Apply explicit restrictions | `app/query_constraints.py` (exclusions, dietary, price) |
| 6. Validate visibility/availability | `app/feed.py` availability + catalog filters |
| 7. Optimize package sizes | V2.30e/k package fit — **verified present** |
| 8. Compare prices | V2.30 cheapest-covering-package — **verified present** |
| 9. Rank | `app/ranking*.py` behind the cold-start gate |
| 10. Explain | `app/explanation.py`, `app/answer_composer.py` |

Price and package optimization running at steps 7-8, *after* eligibility at
steps 3-6, is what Section 26's "price and package optimization must never
override suitability" requires, and it is the existing architecture. V2.31
adds no step and reorders none.

## 8. Unresolved, reported not fixed

| Case | Status |
|---|---|
| `Teriyaki omacka bezlepkova LEE KUM KEE 368 g` | **UNVERIFIABLE locally.** The exact product is absent from the 2140-product fixture but production carries 305 more. A customer naming a product by exact title, brand and pack size is almost certainly reading it off the live site. Recorded as a catalog-parity question, not a proven relevance defect. |
| `Mate kansui?` | Correctly returns nothing (kansui genuinely absent). The generic "I did not find an exact product" message could be more specific; the gate cannot improve it because there is no generic anchor in that query. |
| `Chcem volaco pre pescatarianov` | 0 products. No pescatarian dietary facet exists in the catalog (`pescatar`: 0 hits). A genuine data gap, not a routing one. |
| `Ktore rezance su vhodne na bumbo nambo` | Returns instant noodles; Bún bò Nam Bộ needs rice vermicelli. PARTIALLY_CORRECT — a recipe-knowledge mapping gap. |
| `kolko kusov je v kartone rezancov than thuy` | Returns the right product family but does not answer the carton-quantity question. No case-pack field exists in the catalog. |
