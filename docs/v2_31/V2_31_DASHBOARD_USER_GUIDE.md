# Foodland AI Control Center — Operator Guide

**URL:** `/static/admin_control_center.html`
**Login:** your admin token (`x-admin-token`). READ scope is enough for
everything except recording a quality review, which needs OPERATIONS.

The original dashboard is still at `/static/admin_dashboard.html` and
still works — nothing was removed. The two are linked in both directions.

---

## 1. First five minutes

1. Open the Control Center and paste your admin token.
2. Look at the **green bar under the filter row**. It tells you the exact
   interval the numbers describe, in Bratislava time, and how many records
   in that window are confirmed customers versus unknown origin. If what
   it says disagrees with what you think you selected, believe the bar.
3. Start on **Executive Overview**. Go to **Customer Conversations** when
   a number surprises you — that is where you read what the assistant
   actually said.

## 2. The filter bar

Changing **any** filter reloads **every** section. This is the fix for the
single worst defect the December 2026 audit found: the old dashboard
reloaded only the panel you were looking at, so every other tab kept
showing data from the *previous* period with nothing on screen saying so.

| Filter | Notes |
|---|---|
| **Obdobie** | 24 h, 7/14/30/60/90 days, all history, or a custom range |
| **Prevádzka** | which traffic to count — read §3, it matters |
| **Jazyk** | one of the seven storefront languages |
| **Intent** | e.g. `product_search`, `faq`, `recipe_to_products` |
| **Stav odpovede** | with or without a result |
| **Hľadať v otázke** | free text in the customer's question |

### Periods are not all the same shape

* **7/14/30/60/90 days and custom ranges are calendar-aligned** to
  Bratislava midnights. Two people opening the same period on the same day
  see the identical interval. This is what makes a figure quotable.
* **24 hours is a rolling window** — the trailing 24 hours from now. The
  bar labels it *kĺzavé okno (nie kalendárne)*. Use it for "what is
  happening right now", not for a number you are going to put in a report.
* **All history** has no lower bound. It is the only way to see everything;
  the old dashboard silently capped every period at 90 days.

## 3. Prevádzka (traffic) — the most important control

| Setting | Counts | Use it for |
|---|---|---|
| **Potvrdení zákazníci** *(default)* | only `REAL_CUSTOMER` | anything you will act on or report |
| **Všetka prevádzka (raw)** | everything, including tests | reconciling against the old dashboard's totals |
| **Testovacia prevádzka** | admin, development, evaluation, smoke | checking your own test traffic |
| **Neznámy pôvod** | records with no provenance | seeing how much history predates V2.31 |

**Why you will often see a yellow banner.** Analytics records written
before this release carry no provenance at all. They are counted as
*unknown origin*, never as customers — deliberately, because the December
audit's unique-client figure was unverifiable for exactly this reason. So
for any window reaching back before the deploy, the banner appears and
the customer figures are a **lower bound**, not a measurement. That is
honest, not broken. Narrow the window and the banner goes away.

## 4. Reading the numbers

Three conventions are used everywhere:

* **"nedostupné"** means the metric cannot be measured in this build, and
  the small grey line underneath says why. It does **not** mean zero.
  *Overené nákupy* is permanently unavailable: this service has no order,
  payment or fulfilment integration, so a purchase cannot be observed.
* **"z 216"** under a percentage is its denominator. A rate without a base
  is how the audit's 14.2 % no-result figure became unfalsifiable.
* **"bez menovateľa"** on a rate means the denominator was zero. There is
  no such thing as 0 % click-through on 0 impressions.

### Period comparison

KPIs show a delta against the equivalent preceding period. Green is good
for that metric specifically (for no-result counts, *down* is green). A
percentage change is omitted when the previous value was zero — a jump
from 0 to 12 has no meaningful percentage, so only the absolute change is
shown.

## 5. Section by section

### Executive Overview
Questions, confirmed customers, sessions, no-result counts and rates
(total and customer-only, each with its denominator), unknown intent,
backend errors, latency (median/mean/p95 with sample size), the commerce
funnel, a daily activity chart (green = questions, red segment = no
results) and the intent distribution.

### Customer Conversations
**This is the section the old dashboard did not have.** One row per
question, newest first, with the actual answer the customer saw.

Two different things look similar and are not:

* **"neuložená"** — the answer was never recorded (the question predates
  conversation recording). The answer is permanently unavailable and is
  never reconstructed.
* **"bez výsledku"** — the assistant answered with no products.

A question can be either, both or neither. *Detail konverzácie* expands to
the full question, the full answer, the recommended products with SKU,
price, availability and verified link, the detected and executed intent,
the no-result reason, latency, status, versions, commerce events and
feedback.

Paging is server-side, 50 rows at a time.

### AI Quality Center
Two blocks that are **never added together**:

* **Automatické signály** — machine-observable facts
  (`NO_RESULT`, `ANSWER_NOT_RECORDED`, `BACKEND_ERROR`, `HIGH_LATENCY`,
  `NEGATIVE_FEEDBACK`, `UNKNOWN_INTENT`). A signal is not a verdict.
  "Hallucination" is deliberately absent from this list: no automatic
  check can produce the evidence needed to make that accusation.
* **Ľudské hodnotenia** — what a reviewer concluded.

To record a review you need an OPERATIONS token, the `interaction_id`
(copy it from the conversation detail), a classification and a severity.
`HALLUCINATION`, `WRONG_PRODUCT` and `TECHNICAL_ERROR` **require evidence
text** — the API refuses them without it.

Recording a review changes nothing in production. It does not retrain
anything, edit the catalog, or publish FAQ content. Reviews are
append-only: a later verdict supersedes an earlier one and the earlier one
is kept.

### Commerce Intelligence
The funnel with honest denominators, and per-SKU engagement. Cart
*attempts* and *confirmed* additions are separate columns — a cart
addition is not a purchase and is never presented as one. Duplicate events
are removed before counting and the number removed is shown.

### Product Demand
Failed questions grouped and classified **against the catalog**, ranked by
how many *distinct customers* asked (so one person retrying a typo five
times does not outrank five people asking for the same thing).

`EXACT_PRODUCT_NOT_FOUND` is only ever returned when a direct catalog scan
found zero matching products — never because search came back empty. Open
*Dôkaz z katalógu* to see the evidence.

Before treating a row as an assortment gap, check it against the live
catalog: the evaluation fixture is a snapshot and lags production.

### Recipe Intelligence
Per-dish question counts and no-result rates. **Read the blue note**: any
window reaching back before this release has inflated recipe no-result
rates, because every recipe turn used to record zero products regardless
of what it recommended.

### FAQ & Knowledge
Most useful table: **Nesprávne smerovanie podpory** — questions that read
like support requests but were routed somewhere else. That is where the
next routing fix comes from. Nothing here publishes content; proposed FAQ
additions live in `V2_31_FAQ_ROUTING_REPORT.md` and need human approval.

### Multilingual Intelligence
All seven storefront languages, listed even at zero volume — a language
missing from the table would look like a dashboard bug, whereas a language
present with zero questions is the actual finding. `unknown` is
pre-V2.31 history, shown separately rather than folded into Slovak.
Customer messages are never translated in place.

### Behavioral Intelligence
Two tables, deliberately separate:

* **Ranking CTR (vyhladené)** — the smoothed probability the ranking
  engine uses.
* **Pozorovaná miera preklikov** — the raw clicks ÷ impressions ratio.

These are different numbers. The December audit showed an operator cannot
tell them apart when both are labelled "CTR".

### Release Monitoring
Current version, commit, environment, catalog version, knowledge version,
analytics schema — and the window's questions grouped by the version that
answered them. A group with fewer than 50 questions is marked
*nedostatočná* (insufficient sample).

**A difference between versions is not evidence that a release caused
it.** The section says so explicitly.

### Alerts & Opportunities
Each alert carries its evidence, sample size, affected version,
recommended investigation and the threshold it crossed, so you can
disagree with it. Rate-based alerts do not fire below a minimum
denominator — an alert that fires on three questions teaches you to ignore
alerts.

No alert is emailed or pushed anywhere. External notifications are not
activated in this release.

### Reports & Exports
CSV or JSON, using **exactly** the filters currently set. CSV values are
protected against spreadsheet formula injection: a cell starting with
`=`, `+`, `-` or `@` is quote-prefixed, so a question typed as
`=cmd|'/c calc'!A1` cannot execute when you open the file.

XLSX is not available and the reason is stated rather than a CSV being
renamed.

### System Health
Release identity, timezone source, durable-storage flags, analytics stream
sizes and report limits. **If `foodland_data_dir_configured` is false, fix
it before trusting anything else** — analytics will not survive a redeploy.

### Admin Tools
Link back to the original dashboard (behavioral ranking, FBT pairs,
learning engine, search-quality tools) plus the embeddings rebuild.

## 6. Troubleshooting

| What you see | What it means |
|---|---|
| Yellow provenance banner | the window includes records written before V2.31; customer figures are a lower bound |
| *Neplatný filter* | the server rejected the period or view instead of silently substituting a different one — read the message |
| *nedostupné* on a KPI | cannot be measured in this build; the reason is underneath |
| *bez menovateľa* | the denominator was zero |
| *Výsledok je orezaný* | the window hit the report size limit; narrow it |
| *neuložená* on an answer | that answer was never recorded; it is not recoverable |
| Admin interface returns 404 | no admin token is configured on this deployment at all |
| 403 on recording a review | your token has READ scope; recording needs OPERATIONS |

## 7. Three habits worth having

1. **Read the green bar before quoting a number.** It is the only
   authority on what period and what traffic you are looking at.
2. **Click into the conversation.** An aggregate tells you something
   changed; the actual question and the actual answer tell you what.
3. **Treat "nedostupné" as information.** It means nobody is guessing on
   your behalf.
