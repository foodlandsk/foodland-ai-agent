# V2.32a — Safe Customer Support Intent Routing (Multilingual)

Base: `main` @ `8b91845` (the V2.31 release, live in production).
Scope: complete the support-topic routing V2.31c began, for the four
storefront languages it did not cover, and make English support questions
actually receive the English answer.

Change footprint: **58 insertions, 1 deletion**, three files — the
markers, the English language markers, and a one-line `APP_VERSION`
bump to `2.32.0` so Release Monitoring can compare V2.31 against this
release.

---

## 1. What was measured first

A local probe (no production traffic) ran support questions across all
seven storefront languages plus the topics V2.31c had not implemented.
**12 questions were not routed to support at all.**

### The eight that V2.32a fixes

| Lang | Question | Before | After |
|---|---|---|---|
| CZ | `Kde zadam slevovy kod?` | product_search, **5 products** | faq, discount_code |
| PL | `Chce anulowac zamowienie` | product_search, **5 products** | faq, order_cancellation |
| PL | `Gdzie wpisac kod rabatowy?` | product_search, **5 products** | faq, discount_code |
| HU | `Szeretnem lemondani a rendelest` | product_search | faq, order_cancellation |
| HU | `Miert van zarolva a fiokom?` | product_search | faq, account_blocked |
| HU | `Hol adhatom meg a kedvezmeny kodot?` | product_search | faq, discount_code |
| VI | `Tai sao tai khoan cua toi bi khoa?` | product_search, **5 products** | faq, account_blocked |
| VI | `Nhap ma giam gia o dau?` | product_search, **5 products** | faq, discount_code |

Root cause: V2.31c shipped markers for Slovak, English and German, plus
only the Polish *noun stem* `anuluj` and the Hungarian *noun* `lemondas`.
Customers type the **infinitive** (`anulowac`, `lemondani`), and Czech
writes `slevový` where Slovak writes `zľavový`. Four of seven storefronts
therefore fell through to product search on questions Foodland can
already answer.

### A second, separate defect found during the probe

`detect_query_language()` returned `"sk"` for **every** English support
question:

```
"I need to cancel my order"          -> 0 marker hits -> "sk"
"Where do I enter a discount code?"  -> 1 marker hit  -> "sk"
```

`EN_LANGUAGE_MARKERS` had been tuned for product/recipe/allergen
vocabulary (`ingredients`, `recipe`, `allergic`, `product`), so support
phrasing scored below the two-hit threshold. V2.31c shipped English
escalation text for exactly these questions — **and the customer never
saw it.** That is a defect in V2.31c's own work, reported here rather
than quietly patched over.

## 2. What was implemented

### `app/support_routing.py` — 21 new markers (+39 lines)

| Topic | Added |
|---|---|
| `order_cancellation` | PL `anulowac`, `anulowanie zamowienia`, `zrezygnowac z zamowien`; HU `lemondani`, `lemondom`, `visszamondani`, `rendelest lemond` |
| `account_blocked` | HU `zarolva`, `zarolt`, `letiltva`, `letiltott`; VI `bi khoa`, `khoa tai khoan` |
| `discount_code` | CZ `slevovy kod`, `slevovy kupon`; PL `kod rabatowy`, `kupon rabatowy`; HU `kedvezmeny kod`, `kedvezmenykod`; VI `ma giam gia`, `ma khuyen mai` |

No new topic, no new mechanism, no new routing path — the existing FAQ
gate is simply reached by more phrasings.

### `app/main.py` — 19 English support words (+18 lines)

`cancel, order, account, password, refund, invoice, blocked, need,
where, email, login, register, payment, discount, code, complaint,
support, help, track`

The two-hit threshold is unchanged, so a bare English product name still
does not flip the language.

## 3. Safety verification

Every marker was checked twice, the same discipline V2.31c established.

| Check | Result |
|---|---|
| New support markers vs `data/products.json` (title + description) | **0 hits**, all 21 |
| New support markers vs the 11 627 customer questions in `tests/*.jsonl` | **0 captured** |
| Support-routing volume on the Slovak corpus | **221 occurrences / 220 distinct — unchanged from V2.31c** |
| New English markers: Slovak questions flipped to English | **0 of 11 627** |

Both checks are automated in
`tests/test_support_routing_multilingual_v2_32a.py`, so a future marker
addition cannot regress them by assertion alone.

### Two candidates rejected on evidence

**Slovak `my` (= "we")** was excluded from the English markers despite
being common in English support phrasing. It is the one candidate that
could pair with the pre-existing `do` marker (`"my do …"`) and misdetect
a Slovak sentence as English. The cost of excluding it is that
`"I want a refund"` (one hit) stays `"sk"`; the cost of including it is a
Slovak customer receiving English. The asymmetry decides it.

**A promotions topic** was designed, verified, and then **not shipped**.
Slovak `akcie` means both "promotions" and "stock shares", and the corpus
contains **39 deliberate out-of-domain questions** of the form
`"ake akcie kupit na burze"` ("which shares to buy on the stock
exchange"). A bare `akcie` marker would have captured all 39 and broken
the out-of-domain contract. Narrowing to attested phrasings then revealed
the real reason not to ship it at all: the only corpus-attested promotion
question, `"Ako sa dozviem o akciach a zlavach?"`, **already routes
correctly and retrieval already answers it**. The remaining failures were
phrasings this author invented for the probe, not observed customer
questions. Adding coverage for those would be scope creep on unverified
need. `TestDeliberateScopeBoundaries` locks both decisions.

## 4. Deliberately out of scope

| Gap | Why not fixed |
|---|---|
| `Ako mam skladovat kimchi?` (product storage) | `data/knowledge.json` has **no** product-storage record. Routing it to FAQ would recreate exactly the ROOT-08 fall-through defect V2.31c fixed: reach FAQ, find nothing, fall through to product search. Reported as an open gap. |
| Promotions phrasings | See §3 — the attested case already works. |
| SK/CZ escalation language split | `detect_query_language()` is deliberately English-vs-everything-else ("Czech customers read Slovak text fine"). V2.32a honours that contract rather than rewriting it. The cz/de/pl/hu/vi escalation texts in `support_routing.py` therefore remain unreachable; **only `sk` and `en` are live.** |

That last row is the honest headline limitation: a Polish customer now
gets *correctly routed* to a support answer, but reads it in Slovak.
Routing was the measured defect (five unrelated products); language
selection for the remaining five storefronts is a separate, larger change
to a documented architectural contract.

## 5. Verification

```
tests/test_support_routing_multilingual_v2_32a.py   35 passed
focused routing + FAQ + out-of-domain suites       309 passed
full pytest (six chunks)                          3670 passed, 2 skipped, 0 failed
  chunks: 694 + 455 + 484 + 1106 + 391 + 540 = 3670
  reconciles exactly: 3635 (V2.31 release) + 35 (new) = 3670;
  pytest collects 3672 = 3670 passed + 2 skipped
golden evaluation                                   58/58
conversation evaluation                              7/7
recall@5                           0.4685597391577106  (bit-identical to baseline)
context contamination                                0.000
```

The suite was run as six interleaved file chunks. Two single-process
attempts were abandoned: the first because it had started before the
`APP_VERSION` bump and would have reported on stale bytes, the second
after it spent 55 CPU-seconds across 14 wall-minutes at roughly 4 % CPU
share (the host had 1.5 GB of 15.7 GB free). Chunking changes nothing
about what executes - this suite has no cross-file ordering dependency -
and the totals reconcile exactly, which is the evidence.

No existing test was modified, weakened or skipped. No golden expectation
was changed. No denominator was changed. No holdout was executed. No
production chat request was sent.
