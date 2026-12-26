"""
app/support_routing.py  -  V2.31c Section 21/22: customer-support intent
recognition and honest escalation.

THE DEFECT THIS FIXES (docs/v2_31/V2_31_BASELINE_AUDIT.md, ROOT-08).
Four real customer questions from the December 2026 production audit were
classified as `product_search`, reproduced locally against this exact
code:

    "Potrebujem stornovat objednavku"  -> product_search, 0 products
    "Storno objednavky"                -> product_search, 0 products
    "preco moj ucet blokovany"         -> product_search, 0 products
    "Zlavovy kod"                      -> product_search, 5 iced teas
    "dostanem lepsiu cenu na ico?"     -> product_search, 5 plastic menu boxes

Tracing each one showed TWO distinct causes, not one:

  (a) A MARKER gap. `FAQ_INTENT_MARKERS` contains neither `zlav`/`kupon`
      nor `ico`/`firm` nor `ucet`/`blokovan`, so those questions never
      even reached FAQ retrieval - even though `data/knowledge.json`
      genuinely contains "Kde zadám zľavový kupón?", "Môžem nakupovať na
      firmu?" and the IČO registration records. Pure routing loss on
      questions Foodland can already answer correctly.

  (b) A FALL-THROUGH gap. "Potrebujem stornovat objednavku" DOES satisfy
      `is_faq_intent()` (`objednavku` contains the existing `objednav`
      marker), so FAQ retrieval ran - and found nothing, because the
      knowledge base has zero records about cancelling an order. The
      cascade then fell all the way through to product search and
      answered a support question with "I did not find an exact product".

Fixing only (a) would leave (b): more questions reaching a knowledge base
that cannot answer them, then still falling through to product search.
So this module provides both a topic vocabulary AND an escalation answer
for the case where the topic is recognised but no grounded answer exists.

WHAT THIS MODULE IS NOT. Not a second intent system (Section 21: "Do not
introduce competing intent systems unnecessarily"). It produces a
*topic*, which `app.main.is_faq_intent()` consumes to widen the EXISTING
FAQ gate, and which the existing FAQ branch consumes to decide between a
grounded FAQ answer and an honest escalation. No new workflow, no new
resolver output, no new ranking path.

NEVER FABRICATES BUSINESS FACTS (Section 22). The escalation answer
states that this assistant cannot see orders or accounts and points to
Foodland's own support channel. It never invents a cancellation deadline,
a discount code, a promotion, an account status or an order state. Where
a grounded FAQ record exists, the existing retrieval answers instead -
this is only ever the fallback.

MARKER SAFETY. Every marker below was checked against
`data/products.json` (title + description, normalized) and the hit count
recorded in the comments. Markers with any catalog hits were narrowed or
dropped - a marker that matches product text would route genuine product
searches into support, which is the mirror image of the bug being fixed.
"""
from __future__ import annotations

import re

# --- Topics (Section 21) ---------------------------------------------------
TOPIC_ORDER_CANCELLATION = "order_cancellation"
TOPIC_ORDER_TRACKING = "order_tracking"
TOPIC_ACCOUNT_BLOCKED = "account_blocked"
TOPIC_ACCOUNT_ACCESS = "account_access"
TOPIC_REGISTRATION = "registration"
TOPIC_DISCOUNT_CODE = "discount_code"
TOPIC_B2B_PRICING = "b2b_pricing"
TOPIC_COMPLAINT = "complaint"
TOPIC_INVOICE = "invoice"
TOPIC_PAYMENT_METHODS = "payment_methods"
TOPIC_HUMAN_SUPPORT = "human_support"
TOPIC_GREETING = "greeting"

SUPPORT_TOPICS: tuple[str, ...] = (
    TOPIC_ORDER_CANCELLATION,
    TOPIC_ORDER_TRACKING,
    TOPIC_ACCOUNT_BLOCKED,
    TOPIC_ACCOUNT_ACCESS,
    TOPIC_REGISTRATION,
    TOPIC_DISCOUNT_CODE,
    TOPIC_B2B_PRICING,
    TOPIC_COMPLAINT,
    TOPIC_INVOICE,
    TOPIC_PAYMENT_METHODS,
    TOPIC_HUMAN_SUPPORT,
    TOPIC_GREETING,
)

#: Topics for which `data/knowledge.json` contains NO grounded record, as
#: verified at V2.31 baseline (V2_31_BASELINE_AUDIT.md section 5.2):
#: `storn`/`zruš` -> 0 records, `blokov` -> 0 records,
#: `veľkoobchod` -> 0 records. A question on one of these must be
#: escalated honestly rather than answered from an unrelated FAQ record or
#: dropped into product search. Proposed FAQ content for them is in
#: V2_31_FAQ_ROUTING_REPORT.md and awaits human approval - this module
#: deliberately does not publish it.
TOPICS_WITHOUT_GROUNDED_ANSWER: frozenset[str] = frozenset(
    {TOPIC_ORDER_CANCELLATION, TOPIC_ACCOUNT_BLOCKED}
)

#: Topics that concern a SPECIFIC customer's own order or account, which
#: this service has no integration to read. Even once FAQ content exists,
#: these can only ever be answered generically plus an escalation - the
#: assistant must never imply it inspected an order (Section 22).
TOPICS_REQUIRING_HUMAN_AGENT: frozenset[str] = frozenset(
    {
        TOPIC_ORDER_CANCELLATION,
        TOPIC_ORDER_TRACKING,
        TOPIC_ACCOUNT_BLOCKED,
        TOPIC_COMPLAINT,
        TOPIC_INVOICE,
        TOPIC_HUMAN_SUPPORT,
    }
)

# --- Markers ---------------------------------------------------------------
# PHRASE markers are plain substrings of the normalized message. Each was
# verified to have 0 hits against data/products.json unless noted.
_PHRASE_MARKERS: dict[str, tuple[str, ...]] = {
    TOPIC_ORDER_CANCELLATION: (
        "storn",            # 0 hits - stornovat/storno/stornovanie/stornujem
        "zrusit objednav",  # 0 hits
        "zrusenie objednav",
        "zrusit obj",
        "zrust objednav",   # common misspelling (missing "i")
        "cancel order",
        "cancel my order",
        "zrusit zasielku",
        "odvolat objednav",
        "anuluj",           # 0 hits - PL anulowac / HU annullal
        "annullal",
        "stornieren",       # DE
        "bestellung stornieren",
        "huy don hang",     # VI
        "lemondas",         # HU lemondas (cancellation)
        # V2.32a - PL/HU VERB forms, which is how these questions are
        # actually typed. V2.31c shipped only the PL stem "anuluj" and the
        # HU noun "lemondas", so the infinitives fell straight through to
        # product search. Measured before this change: "Chce anulowac
        # zamowienie" -> product_search with 5 products, and "Szeretnem
        # lemondani a rendelest" -> product_search. Every marker here was
        # verified at 0 hits against data/products.json and 0 new captures
        # across the 11 627 customer questions in tests/*.jsonl.
        "anulowac",                 # PL
        "anulowanie zamowienia",    # PL
        "zrezygnowac z zamowien",   # PL
        "lemondani",                # HU
        "lemondom",                 # HU
        "visszamondani",            # HU
        "rendelest lemond",         # HU
    ),
    TOPIC_ORDER_TRACKING: (
        "kde je moja objednav",
        "stav objednav",
        "stav mojej objednav",
        "sledovanie zasielky",
        "track my order",
        "where is my order",
        "sendungsverfolgung",
        "gdzie jest moje zamowienie",
    ),
    TOPIC_ACCOUNT_BLOCKED: (
        "blokovan",   # 0 hits - blokovany/zablokovany/blokovane
        "zablokov",
        "blocked",
        "gesperrt",
        "zablokowan",
        "deaktivovan",
        # V2.32a - HU and VI had no blocked-account marker at all.
        # Measured: "Miert van zarolva a fiokom?" and "Tai sao tai khoan
        # cua toi bi khoa?" both returned product_search. 0 catalog hits.
        "zarolva",          # HU
        "zarolt",           # HU
        "letiltva",         # HU
        "letiltott",        # HU
        "bi khoa",          # VI
        "khoa tai khoan",   # VI
    ),
    TOPIC_ACCOUNT_ACCESS: (
        "neviem sa prihlasit",
        "nemozem sa prihlasit",
        "nejde mi prihlasit",
        "zabudnute heslo",
        "zabudol som heslo",
        "zabudla som heslo",
        "reset hesla",
        "zmena hesla",
        "cannot log in",
        "can not log in",
        "forgot my password",
        "passwort vergessen",
    ),
    TOPIC_REGISTRATION: (
        "potvrdzovaci e-mail",
        "potvrdzovaci email",
        "overovaci e-mail",
        "overovaci email",
        "verification email",
        "aktivacny e-mail",
        "aktivacny email",
    ),
    TOPIC_DISCOUNT_CODE: (
        "zlavovy kod",
        "zlavovy kupon",
        "zlavove kody",
        "kod na zlavu",
        "kupon na zlavu",
        "discount code",
        "promo code",
        "promokod",
        "promo kod",
        "rabattcode",
        "rabatt kod",
        "kupony",
        # V2.32a - CZ/PL/HU/VI. V2.31c covered SK, EN and DE only, so four
        # of the seven storefronts fell through to product search on a
        # question Foodland can already answer ("Kde zadam zlavovy
        # kupon?"). Measured before this change: "Kde zadam slevovy kod?"
        # (CZ), "Gdzie wpisac kod rabatowy?" (PL) and "Nhap ma giam gia o
        # dau?" (VI) each returned 5 unrelated products; the HU form
        # returned product_search. 0 catalog hits each.
        "slevovy kod",      # CZ
        "slevovy kupon",    # CZ
        "kod rabatowy",     # PL
        "kupon rabatowy",   # PL
        "kedvezmeny kod",   # HU
        "kedvezmenykod",    # HU
        "ma giam gia",      # VI
        "ma khuyen mai",    # VI
    ),
    TOPIC_B2B_PRICING: (
        "na ico",
        "na firmu",
        "pre firmu",
        "firemny nakup",
        "firemna objednav",
        "velkoobchodne ceny",
        "velkoobchodna cena",
        "velkoobchodny cennik",
        "wholesale price",
        "b2b",
        "na dic",
        "lepsiu cenu na ico",
    ),
    TOPIC_COMPLAINT: (
        "chcem reklamovat",
        "podat reklamaciu",
        "poskodeny produkt",
        "poskodena zasielka",
        "file a complaint",
    ),
    TOPIC_INVOICE: (
        "potrebujem fakturu",
        "poslite mi fakturu",
        "faktura k objednav",
        "danovy doklad",
        "need an invoice",
    ),
    # Cash on delivery and payment methods. data/knowledge.json DOES
    # answer these ("Aké spôsoby platby sú k dispozícii?", "Doručujete
    # tovar domov aj s dobierkou?") and best_direct_faq_answer() already
    # has a precise shortcut for them - but FAQ_INTENT_MARKERS had no
    # "dobierk" entry, so "chcem objednat na dobierku" never reached that
    # shortcut at all ("objednat" does not contain the existing "objednav"
    # marker either). Verified 0 blast-radius hits for every marker here.
    TOPIC_PAYMENT_METHODS: (
        "dobierk",
        "cash on delivery",
        "nachnahme",
        "za pobraniem",
        "utanvet",
        "platba kartou",
        "osobny odber",
        "osobne vyzdvihnutie",
    ),
    TOPIC_HUMAN_SUPPORT: (
        "zivy operator",
        "ludsky operator",
        "chcem hovorit s clovekom",
        "chcem cloveka",
        "kontakt na podporu",
        "zakaznicka podpora",
        "zakaznicky servis",
        "customer support",
        "speak to a human",
        "kundenservice",
    ),
}

# WORD markers are matched with ASCII word boundaries, for short tokens
# where a bare substring would be unsafe. Verified hit counts noted.
#   "ico"   -> 0 as a word (55 as a bare substring: articokovy, ...)
#   "ucet"  -> 0,  "konto" -> 0,  "heslo" -> 0,  "storno" -> 0
#   "zlava"/"zlavu"/"kupon" -> 0,  "firma"/"firmu" -> 0
#   "faktura" -> 0,  "reklamacia" -> 0,  "operator" -> 0
_WORD_MARKERS: dict[str, tuple[str, ...]] = {
    TOPIC_ACCOUNT_BLOCKED: ("blokovany", "blokovane"),
    TOPIC_ACCOUNT_ACCESS: ("ucet", "konto", "heslo"),
    TOPIC_DISCOUNT_CODE: ("zlava", "zlavu", "zlavy", "kupon", "kupony"),
    TOPIC_B2B_PRICING: ("ico", "firma", "firmu"),
    TOPIC_COMPLAINT: ("reklamacia", "reklamaciu"),
    TOPIC_INVOICE: ("faktura", "fakturu"),
    TOPIC_HUMAN_SUPPORT: ("operator",),
}

#: Greeting tokens across the seven storefront languages. Verified 0
#: catalog hits as words.
_GREETING_WORDS: tuple[str, ...] = (
    "ahoj", "cau", "caute", "zdravim", "dobry", "dobre", "hello", "hi", "hey",
    "hallo", "guten", "czesc", "witam", "dzien", "szia", "sziasztok", "jo",
    "xin", "chao", "halo", "zdravicko",
)

#: Filler that may accompany a bare greeting without making it a real
#: question. Anything ELSE in the message means the customer asked
#: something, and the greeting must not win (mixed intent, Section 21).
_GREETING_FILLER: frozenset[str] = frozenset(
    {
        "den", "dobry", "dobre", "rano", "vecer", "prajem", "vam", "tag", "morgen",
        "abend", "napis", "tu", "som", "sa", "mam", "a", "ja", "pekny", "krasny",
        "there", "good", "day", "morning", "evening", "chao", "ban", "xin",
    }
)

#: Topics whose markers are ordinary content words that can legitimately
#: appear INSIDE a product question. "na firmu" is the clear case: "Chcem
#: nakupovat ryzu na firmu, kolko kusov odporucate?" is a genuine bulk
#: product request that merely mentions a company - and the existing
#: regression suite locks it to `related_products`
#: (tests/test_faq_reachability_v2_26.py::
#: test_bulk_company_product_question_not_swallowed and
#: tests/test_related_subject_direct_guard_v2_24y.py::
#: test_bulk_company_quantity_untouched, both of which this fix was caught
#: by). Section 21 requires mixed intent to be preserved, so these topics
#: stand down whenever the message ALSO makes a product request.
#:
#: The "hard" topics are deliberately NOT in this set: a message
#: containing "stornovat objednavku" or "ucet blokovany" is a support
#: request whatever else it mentions.
_PRODUCT_GUARDED_TOPICS: frozenset[str] = frozenset(
    {TOPIC_B2B_PRICING, TOPIC_PAYMENT_METHODS, TOPIC_DISCOUNT_CODE}
)

#: Unmistakable product-request phrasing. A message carrying any of these
#: is asking WHICH PRODUCT or HOW MUCH OF IT to buy, which no support
#: topic should outrank. Kept deliberately narrow - a recommendation
#: request ("odporuc...") or an explicit quantity/pack-size question -
#: rather than any mention of a product noun, so a plain "mam zlavovy kod
#: na ryzu?" still routes to the discount FAQ.
_PRODUCT_REQUEST_MARKERS: tuple[str, ...] = (
    "odporuc",          # odporucate / odporucas / odporucit / odporucte
    "kolko kusov",
    "kolko baleni",
    "ake balenie",
    "ake velke balenie",
    "ktore balenie",
    "aku velkost",
    "ktory produkt",
    "ktore produkty",
    "aky produkt",
    "recommend",
    "which product",
    "what size",
    "how many packs",
)


def _makes_product_request(normalized: str) -> bool:
    return any(marker in normalized for marker in _PRODUCT_REQUEST_MARKERS)


_NON_WORD = re.compile(r"[^a-z0-9]+")


def _normalize(message: str) -> str:
    """Accent-folded, lowercase, punctuation-collapsed.

    Reuses `app.search.normalize()` - the project's single normalizer,
    already relied on by every existing marker check - and additionally
    collapses punctuation to spaces, because `normalize()` keeps `?`/`!`
    and a marker like "na ico" must still match "na ico?". Imported lazily
    so this module stays importable without loading the catalog."""
    from app.search import normalize

    folded = normalize(message or "")
    return " " + _NON_WORD.sub(" ", folded).strip() + " "


def _has_word(haystack: str, word: str) -> bool:
    return f" {word} " in haystack


def is_greeting_only(message: str) -> bool:
    """True only when the message is a greeting AND NOTHING ELSE.

    "ahoj" -> True. "ahoj, mate ryzu?" -> False: the customer asked for a
    product and that must keep routing to product search. Preserving
    mixed intent is an explicit Section 21 requirement, and a greeting
    detector that swallows the rest of the sentence is the easiest way to
    break it."""
    normalized = _normalize(message)
    tokens = [t for t in normalized.split() if t]
    if not tokens or len(tokens) > 6:
        return False
    if not any(token in _GREETING_WORDS for token in tokens):
        return False
    return all(token in _GREETING_WORDS or token in _GREETING_FILLER for token in tokens)


def support_topic(message: str) -> str | None:
    """The support topic this message is about, or None.

    Topic order is significant and deliberate: a message mentioning both
    an order cancellation and an account resolves to the cancellation,
    because that is the action the customer is asking for. The greeting
    topic is checked LAST and only in its greeting-only form, so it can
    never outrank a real question."""
    normalized = _normalize(message)

    product_request = _makes_product_request(normalized)

    for topic in SUPPORT_TOPICS:
        if topic == TOPIC_GREETING:
            continue
        # Mixed intent: a product request outranks the "soft" topics whose
        # markers are ordinary content words (see _PRODUCT_GUARDED_TOPICS).
        if product_request and topic in _PRODUCT_GUARDED_TOPICS:
            continue
        for phrase in _PHRASE_MARKERS.get(topic, ()):  # substring markers
            if phrase in normalized:
                return topic
        for word in _WORD_MARKERS.get(topic, ()):      # word-boundary markers
            if _has_word(normalized, word):
                return topic

    if is_greeting_only(message):
        return TOPIC_GREETING
    return None


#: Topics that must NOT widen the FAQ gate. A bare greeting is reported as
#: a topic for analytics, but `data/knowledge.json` has no greeting
#: record, so sending it to FAQ retrieval would only add a failed lookup
#: in front of whatever the cascade already does with it - and changing
#: how greetings are answered is not part of this fix.
_NON_FAQ_TOPICS: frozenset[str] = frozenset({TOPIC_GREETING})


def is_support_query(message: str) -> bool:
    """Whether this message is a customer-support request that FAQ
    retrieval should be given a chance at.

    Consumed by `app.main.is_faq_intent()` to widen the EXISTING FAQ gate
    rather than to open a second routing path."""
    topic = support_topic(message)
    return topic is not None and topic not in _NON_FAQ_TOPICS


def needs_human_agent(topic: str | None) -> bool:
    return bool(topic) and topic in TOPICS_REQUIRING_HUMAN_AGENT


def has_grounded_answer_expected(topic: str | None) -> bool:
    """Whether `data/knowledge.json` is expected to be able to answer this
    topic at all. False for the topics measured as having zero records at
    baseline - used to decide between "retrieval missed" and "there is
    genuinely nothing to retrieve"."""
    return bool(topic) and topic not in TOPICS_WITHOUT_GROUNDED_ANSWER


# --- Escalation answers ----------------------------------------------------
# Friendly, personal, never technical about "the AI" (Section 22). Never
# state a deadline, a fee, a code, a promotion or an account status: this
# service has no order or account integration, so any such claim would be
# invented. Slovak is the default; the other six storefront languages are
# provided so an escalation never silently switches language on the
# customer.

_ESCALATION_BY_LANGUAGE: dict[str, dict[str, str]] = {
    "sk": {
        "order_cancellation": (
            "So zrušením objednávky vám rada pomôžem cez našu zákaznícku podporu - "
            "ja sama do objednávok nevidím, takže ich neviem meniť ani rušiť. "
            "Napíšte nám prosím na eshop@foodland.sk alebo zavolajte, "
            "a uveďte číslo objednávky - kolegovia to s vami vyriešia."
        ),
        "account_blocked": (
            "Mrzí ma to. K stavu konkrétneho účtu sa nedostanem, takže vám neviem "
            "povedať, prečo je zablokovaný. Ozvite sa prosím našej podpore na "
            "eshop@foodland.sk a uveďte e-mail, ktorým ste sa registrovali - "
            "kolegovia to overia a odblokujú."
        ),
        "generic": (
            "S týmto vám najlepšie pomôžu kolegovia zo zákazníckej podpory - "
            "do objednávok ani účtov sa ja nedostanem. Napíšte nám prosím na "
            "eshop@foodland.sk a radi to s vami vyriešia."
        ),
    },
    "cz": {
        "order_cancellation": (
            "Se zrušením objednávky vám ráda pomůžu přes naši zákaznickou podporu - "
            "já sama do objednávek nevidím, takže je neumím měnit ani rušit. "
            "Napište nám prosím na eshop@foodland.sk a uveďte číslo objednávky."
        ),
        "account_blocked": (
            "Mrzí mě to. Ke stavu konkrétního účtu se nedostanu. Ozvěte se prosím "
            "naší podpoře na eshop@foodland.sk a uveďte e-mail, kterým jste se "
            "registrovali."
        ),
        "generic": (
            "S tímto vám nejlépe pomohou kolegové ze zákaznické podpory - "
            "napište nám prosím na eshop@foodland.sk."
        ),
    },
    "en": {
        "order_cancellation": (
            "I am happy to help you cancel an order through our customer support - "
            "I cannot see or change orders myself. Please email eshop@foodland.sk "
            "with your order number and the team will take care of it."
        ),
        "account_blocked": (
            "I am sorry about that. I cannot see the status of an individual "
            "account, so I cannot tell you why it is blocked. Please contact "
            "eshop@foodland.sk with the email address you registered with and the "
            "team will check it for you."
        ),
        "generic": (
            "Our customer support team can help you best with this - I cannot "
            "access orders or accounts myself. Please email eshop@foodland.sk."
        ),
    },
    "de": {
        "order_cancellation": (
            "Bei einer Stornierung hilft Ihnen unser Kundenservice gerne weiter - "
            "ich selbst kann Bestellungen weder einsehen noch ändern. Schreiben Sie "
            "uns bitte an eshop@foodland.sk und nennen Sie Ihre Bestellnummer."
        ),
        "account_blocked": (
            "Das tut mir leid. Den Status eines einzelnen Kontos kann ich nicht "
            "einsehen. Bitte wenden Sie sich an eshop@foodland.sk und nennen Sie die "
            "E-Mail-Adresse, mit der Sie sich registriert haben."
        ),
        "generic": (
            "Damit hilft Ihnen unser Kundenservice am besten weiter - bitte "
            "schreiben Sie an eshop@foodland.sk."
        ),
    },
    "pl": {
        "order_cancellation": (
            "Z anulowaniem zamowienia pomoze Panstwu nasz dzial obslugi klienta - "
            "ja nie mam wgladu w zamowienia. Prosze napisac na eshop@foodland.sk "
            "i podac numer zamowienia."
        ),
        "account_blocked": (
            "Przykro mi. Nie mam wgladu w status konkretnego konta. Prosze "
            "skontaktowac sie z eshop@foodland.sk i podac adres e-mail uzyty przy "
            "rejestracji."
        ),
        "generic": (
            "Najlepiej pomoze Panstwu nasz dzial obslugi klienta - prosze napisac "
            "na eshop@foodland.sk."
        ),
    },
    "hu": {
        "order_cancellation": (
            "A rendeles lemondasaban az ugyfelszolgalatunk tud segiteni - en nem "
            "latom es nem tudom modositani a rendeleseket. Kerjuk, irjon az "
            "eshop@foodland.sk cimre, es adja meg a rendelesszamot."
        ),
        "account_blocked": (
            "Sajnalom. Egy konkret fiok allapotat nem latom. Kerjuk, irjon az "
            "eshop@foodland.sk cimre azzal az e-mail cimmel, amivel regisztralt."
        ),
        "generic": (
            "Ebben az ugyfelszolgalatunk tud a legjobban segiteni - kerjuk, irjon "
            "az eshop@foodland.sk cimre."
        ),
    },
    "vi": {
        "order_cancellation": (
            "Ve viec huy don hang, bo phan cham soc khach hang cua chung toi se ho "
            "tro ban - toi khong the xem hay thay doi don hang. Vui long gui email "
            "den eshop@foodland.sk kem ma don hang."
        ),
        "account_blocked": (
            "Toi rat tiec. Toi khong the xem trang thai cua mot tai khoan cu the. "
            "Vui long lien he eshop@foodland.sk kem dia chi email ban da dang ky."
        ),
        "generic": (
            "Bo phan cham soc khach hang cua chung toi se ho tro ban tot nhat - "
            "vui long gui email den eshop@foodland.sk."
        ),
    },
}


def escalation_answer(topic: str | None, language: str = "sk") -> str | None:
    """A friendly, grounded escalation for a recognised support topic that
    this service cannot answer itself.

    Returns None when the topic does not need escalation, so the caller
    keeps its existing behaviour for everything else. Falls back to
    Slovak - the primary storefront language - for any language code
    without its own text, rather than answering in a language the
    customer did not use when Slovak is at least the house language."""
    if not needs_human_agent(topic):
        return None
    texts = _ESCALATION_BY_LANGUAGE.get((language or "sk").lower()) or _ESCALATION_BY_LANGUAGE["sk"]
    return texts.get(topic) or texts["generic"]
