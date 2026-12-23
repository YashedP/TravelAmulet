---
title: "Answering"
description: "How a question becomes an answer, and what keeps it honest"
order: 7
---

# Answering

How the AI service turns a question into an answer: `ai/src/travelamulet_ai/answers/`. The events it
sends are the contract in [Internal API](internal-api.md).

## The Steps

```text
question
   |
 read ----- a model fills a form, and code checks it. Without a model: rules
   |  \
   |   \--- not for a travel guide ------------------------------> no good information
 search --- places inside the limits; two passes at most
   |  \---- nothing, or a place nobody has heard of -------------> no good information
 check ---- climate and advisory tools, and the limits numbers can decide
   |  \---- no place keeps to them ------------------------------> no good information
   |
   +------- no model, no budget ---> publish ---------------------> search results
   |
 select --- a model picks places from passages. No tools
   |  \---- no passage answers it -------------------------------> no good information
 gather --- a small search inside those places for each need
   |
 publish -- `places`: the page is useful from here on
   |
 write ---- a model fills the table. No tools
   |  \---- failed, or too few claims are true ------------------> search results
 finish --- lead, claims, `done`                                   written answer
```

It is a LangGraph graph with eight steps and no way back, so an answer takes at most three model
calls, eight climates, and seven searches: the first one, a wider one, and one for each need.

**Why a graph and not one prompt.** Four things have to happen between reading the question and
writing: search needs the limits, the climate has to rule places out, someone has to say "nothing
here answers this" before the page draws a table, and the places have to appear before the text.
Each of these can fail in its own way and still has to end in something the page can show. The
edges are those endings, and each has a test.

**Why not an agent that decides what to do next.** It would choose its tools after reading pages
that anyone can edit. Here the tools follow from the question alone.

**What LangGraph adds** is small: the edges are data that is checked when the graph is built, and
events pass from any step to the page. A page of plain `async` code would do the same. It costs
46 MB of memory and 3 MB of packages, more than half of it for tracing to a service we do not use.

## Reading The Question

`reading.py` turns a question into a `Reading`: months, regions to stay in and to stay out of,
budget, length, traveller, weather, the columns of the table, and whether a travel guide can answer
it at all. Two readers fill it:

- **With a model:** one structured reply, then checks. A region has to be in the question and has
  to be a real article. An amount has to be a number in the question. A heading has to share a word
  with it.
- **Without one:** rules for names, months, prices, and "not". They always run. A region to stay
  out of that the model missed is added from here, because ignored regions were the largest cause
  of bad searches.

`regions.py` turns names into articles that search can be limited to. It knows every place, the
names people use ("SE Asia", "the Med"), and areas that Wikivoyage has an article but no
hierarchy for, such as the Alps. Those are lists of articles in `search/filters.py`.

- **"Flying from London"** is no limit, and neither is "Escaping a grey European January".
- **"Nice", "Reading", and "Orange"** are towns, so a small place counts only behind a word such as
  "in" or "not".
- **"The Sahel"** has an article with nothing filed below it. A limit to it would find nothing, so it
  stays a word of the search.

## Safeguards

| Safeguard | Without it |
| --- | --- |
| **The quote has to be in the passage**, word for word. Case, accents, spaces, and signs may differ | Invented facts with a source beside them |
| **Offsets are computed here**, never taken from the model | Wrong words marked on the page |
| **Every number and name in a claim has to be in its quote** or in the place's name | "700 routes" becomes "900 routes" |
| **A third of a claim's words has to come from its quote** | A true quote below an unrelated sentence |
| **A "not" in the quote may not get lost** | "Not safe to swim" becomes "safe to swim" |
| **Links, mail addresses, phone numbers, and markup** end a claim | A stranger's advertisement on our page |
| **The opening paragraph is put together by code** from claims that passed | An unchecked summary of checked facts |
| **Climate and advisories are written by code** from the tools' data | A model that remembers last year's advisory |
| **An unknown climate stays unknown** and is named in `not_checked` | Silence that reads like "it fits" |
| **A country keeps its place** when one town's climate does not fit, only lower | Chile ruled out by Santiago |
| **The time for all steps is limited** to 75 seconds, below the Go API's 90 | A visitor who sees an error instead of the places |
| **When the visitor leaves,** the model call is cancelled | Paying for answers nobody reads |
| **When two re-rankings run or wait,** the next search keeps the order it has | With eight visitors at once, 18 of 60 answers ran out of time |

What these checks cannot see: whether the quote is true, and whether a sentence with the right words
twists the meaning. They compare words, not meaning.

## Text That Speaks To A Model

Anyone can edit Wikivoyage, so every passage is treated as written by a stranger. In order of what
they are worth:

1. **The calls that read passages have no tools.** They can return numbers, column ids, quotes, and
   short sentences, and nothing else.
2. **Tools and their arguments are fixed before a passage is read.** They follow from the question
   and from search.
3. **A model cannot name a source, a place, or a link.** It returns numbers of what it was given.
4. **The citation check** above.
5. **Passages are framed as data**, and cannot close their frame: `<` and `>` in them are replaced.
6. **The scanner** (`scan.py`) knows wordings that are meant for a model. A match is neither read
   nor shown. It runs when an article is loaded, and again before an answer, over each passage and
   over pairs of passages of one place, because an instruction can be cut in two.

On all 402,831 passages the scanner flags about 20, and none of them is an attack: a mistyped link,
hidden characters, and phrases that sound like orders. Losing those is cheap.

## What The Visitor Sees

| Ending | When | The page |
| --- | --- | --- |
| **Written answer** | | A paragraph, and a table of places against needs with a source for every claim |
| **Search results** | No model, no budget, a failure on the way, or too few claims that hold | Up to five places with their passages, climate, and advisory. The sentence closest to the question is marked |
| **No good information** | The question is not for a travel guide, contradicts itself, names an unknown place, or no passage answers it | One sentence that says which |
| **An error** | Search itself fails | "Could not be loaded", with a retry |

`done.decline_reason` says which of these it was: `live_information`, `personal_advice`,
`not_travel`, `impossible`, `unknown_place`, `limits_not_met`, or `not_in_guide`. The sentences for
the visitor are in `writing.py`. No model writes them.

**Without a model** only the form of a question can end it, such as "a free table tonight", and an
invented place. Everything else gets search results: no score separates the questions that have an
answer ([Search quality](search-quality.md#questions-without-a-good-answer)).

## Following One Answer

```text
POST /v1/answers
└─ answer                     ending, model, prompt and index version, number of places
   ├─ answer read
   │  └─ chat MODEL           tokens, cost, time to the first text
   ├─ answer search           candidates, suspicious passages
   │  └─ search               limits, words, embed, vectors, merge, rerank, load
   ├─ answer check            places dropped and demoted
   │  └─ execute_tool NAME    one for each call
   ├─ answer select, answer gather, answer publish
   ├─ answer write            claims written and verified, and why others were dropped
   └─ answer finish
```

In Tempo: `{resource.service.name="travelamulet-ai" && name="answer"}`, and for the bad ones
`{name="answer" && span.travelamulet.ending="error"}`.

No question, passage, or place is in a span, a metric's label, or a log line.

Panels for a dashboard (Prometheus, metric names as the collector writes them):

| Panel | Query |
| --- | --- |
| Answers by ending | `sum by (travelamulet_ending) (rate(travelamulet_answer_duration_seconds_count[5m]))` |
| Time to the places, 95% | `histogram_quantile(0.95, sum by (le) (rate(travelamulet_answer_time_to_places_seconds_bucket[5m])))` |
| Time of each step, 95% | `histogram_quantile(0.95, sum by (le, travelamulet_answer_step) (rate(travelamulet_answer_step_duration_seconds_bucket[5m])))` |
| Share of claims that hold | `sum(rate(travelamulet_answer_claims_total{travelamulet_claim_result="verified"}[1h])) / sum(rate(travelamulet_answer_claims_total[1h]))` |
| Why claims are dropped | `sum by (travelamulet_claim_result) (increase(travelamulet_answer_claims_total[1d]))` |
| Why answers are declined | `sum by (travelamulet_decline_reason) (increase(travelamulet_answer_duration_seconds_count{travelamulet_ending="declined"}[1d]))` |
| Passages that speak to a model | `increase(travelamulet_answer_suspicious_passages_total[1d])` |

Dashboards live with the monitoring stack, in another repository, so they are not files here.

## When I Would Not Build This

- **One prompt is enough** when the evidence is a few trusted documents, nothing has to appear
  before the text, and a wrong sentence is an annoyance: an internal search over a handbook. Put
  the passages in, ask for quotes, and check them. The citation check is the part to keep.
- **Without strangers' text** the scanner and the frame are not worth their upkeep.
- **For questions about one place** ("what to eat in Lisbon") a table of places is the wrong form.
- **With many languages** the rules and the check by words would need work for each. A model that
  judges whether a quote supports a claim would then be the better check, for a second call.
