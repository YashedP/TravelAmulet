---
title: "Internal API"
description: "The contract between the Go API and the Python AI service"
order: 9
---

# Internal API

What the Go API asks of the Python AI service. Only the Go API can reach that service. The Go
side is `internal/aiservice`, and the tests in `internal/app/travel_answer_test.go` play the
Python side: every way an answer can end or break is a case there.

| Endpoint | State | Described in |
| --- | --- | --- |
| `POST /v3/answers` | Running, in `ai/src/travelamulet_ai/answers/` | This page, and [Answering](answering.md) for how |
| `GET /v3/answers/version` | Running | This page |
| `POST /v1/search` | Running | `ai/src/travelamulet_ai/search/api.py` |
| `GET /v1/places/{id}/climate`, `/advisory` | Running | [Tools](tools.md#over-http) |

**When the first two are missing**, as in a version from before them, they answer 404. The Go API then calls `POST /v1/search` and shows
search results with the reason `model_unavailable`. Adding the endpoints needs no change in Go.

**Versions.** The path holds the version. New fields may be added at any time: both sides ignore
fields they do not know. A new event, or another meaning of a field, needs the next number,
such as `/v4/answers`.

| Version | What changed |
| --- | --- |
| 1, gone | |
| 2, 24 December 2026 | `no_information` may come after `places`. `done.decline_reason` is part of the contract. `not_checked` is also sent in search-only mode, and says why with `no_information` |
| 3, 24 December 2026 | `candidates` may come before `places`, and then `no_information` too |

**Python answers version 2 as well,** without `candidates`, and Go asks for it when version 3 is missing. A release
replaces the two sides minutes apart and a visitor can meet both, so each has to work with the one before. Version 2 can go
once `deploy/base/releases.yaml`, whose checks still ask for it, and Go no longer name it.

## Who Does What

| Python | Go |
| --- | --- |
| Reads the question, searches, writes, checks every cite | Validates the question, limits visitors, caches and stores answers |
| Guards the daily budget and says when it is used up | Passes that on. It has no budget of its own |
| Names places by their id, such as `wv-19798` | Adds the page address, region, revision, climate, and advisory |
| Sends passages with their text | Adds the article, link, and date |

So **do not send climates or advisories**. Go reads them when `places` arrives.

## `POST /v3/answers`

```json
{"question": "Somewhere warm in February with good climbing", "write": true}
```

- `question` is 1 to 400 code points, trimmed, on one line, without control characters.
- `write: false` means that this visitor has used up their own written answers for today. Do not
  call the model for anything. Send `mode: "search_only"` with `reason: null`; Go fills it in.
- `traceparent` continues the visitor's trace.
- **When Go closes the connection, stop**, the model call included. The visitor left, or the time
  is up: 90 seconds for everything (`ASK_TIMEOUT`).

### Before The Stream

| Status | When | The visitor sees |
| --- | --- | --- |
| `200` | The stream starts. Send it even when nothing is found or no model is configured | |
| `504` | The database took too long | `search_timeout`, with a retry |
| `503`, `500` | Not even search works | `search_unavailable`, with a retry |
| `404`, `405`, `501` | This version has no answers | Search results through `POST /v1/search` |

The body of an error is not read. A model that is missing, slow, over budget, or broken is
**never** an error status: search results still help.

### The Stream

`content-type: text/event-stream`, UTF-8. Each event has the lines `event:` and `data:` and an
empty line at the end. `data` is one JSON object of at most 2 MB. Flush after each event.

| # | Event | How often | When |
| --- | --- | --- | --- |
| 1 | `start` | Once, first | As soon as the question is read. The page draws its table from it |
| 2 | `candidates` | At most once, before `places` | Only when `mode` is `written`: what search found, before a model chooses from it |
| 3 | `places` | Once, or never when nothing was found | As soon as the places are chosen. **Do not wait for the model to write** |
| 4 | `lead` | 0 or more, `index` 0, 1, 2... | Only when `mode` is `written` |
| 5 | `claim` | 0 or more, after all `lead` | Only when `mode` is `written`. By place in rank order, and a `caution` last within a place |
| 6 | `mode` | At most once, after `places` | Writing has to stop. Nothing but `done` may follow |
| 7 | `done` or `error` | Once, last | |

**Send a comment line, `: keep-alive`, at least every 10 seconds** while nothing else is sent.
After 25 seconds of silence Go takes the service for dead.

### `start`

```json
{
  "mode": "written",
  "reason": null,
  "resets_at": null,
  "month": 2,
  "phrases": [
    {"text": "Somewhere ", "need_id": null},
    {"text": "warm in February", "need_id": "warm"},
    {"text": " with ", "need_id": null},
    {"text": "good climbing", "need_id": "climbing"}
  ],
  "needs": [
    {"id": "warm", "label": "Warm in February", "kind": "weather"},
    {"id": "climbing", "label": "Good climbing", "kind": "guide"}
  ]
}
```

| Field | Rule |
| --- | --- |
| `mode` | `written` when you intend to write, or `search_only` |
| `reason` | `null` when written. Otherwise `model_unavailable` or `daily_limit`, see [below](#which-reason) |
| `resets_at` | Required with `daily_limit`: when the budget is free again, with a zone. Otherwise `null` |
| `month` | 1 to 12, or `null` when the question names none |
| `phrases` | The question cut into pieces. **Joined they must equal `question` exactly**, or Go shows the question without links. `[]` is fine in search-only mode |
| `needs` | At most 5, with different ids. At most one `weather`, and only with a `month`. `label` is about 20 characters. `kind` is `weather`, `guide`, or `safety`. `[]` is fine in search-only mode |

In search-only mode Go looks for the name of a month itself when `month` is `null`.

### `places`

```json
{
  "places": [
    {
      "place_id": "wv-36133",
      "matches": [
        {"passage_id": "5e0c...", "start": 0, "end": 30, "quote": "The best time to climb is prob"},
        {"passage_id": "77ab..."}
      ]
    }
  ],
  "passages": [
    {
      "id": "5e0c...",
      "source": "wikivoyage",
      "place_id": "wv-36133",
      "section_path": "Do > Climbing",
      "text": "The best time to climb is probably during the winter months..."
    },
    {
      "id": "advisory-thailand",
      "source": "advisory",
      "place_id": "wv-36133",
      "section_path": "",
      "text": "Exercise increased caution...",
      "country": "Thailand",
      "url": "https://travel.state.gov/...",
      "issued_at": "2026-07-07T00:00:00Z"
    }
  ]
}
```

- **1 to 5 places, best first.** Only the kinds `country`, `region`, `city`, `district`, and
  `park` have a page. Go drops others.
- **`matches`:** the 1 to 3 passages that made search pick the place, in both modes. Leave out
  `start`, `end`, and `quote` together when you do not know the words.
- **`passages`: every passage that a match or any later event names.** Nothing can be added later.
  A passage may belong to another place than the ones in `places`.
- `id` is the one in the table `passages`. `text` is exactly the string the offsets count in.
- `country`, `url`, and `issued_at` are for `advisory` only. `url` must start with
  `https://travel.state.gov/`.

### `candidates`

The same form as `places`, with 1 to 5 places in the order of search. They come after the tools have ruled places out.
The model chooses from up to ten, so `places` can name one that was no candidate. `lead` and `claim` refer to `places` only.
When Go cannot prepare them, it leaves the event out. When anything breaks after them, Go shows them as `places` with `mode`
and `done`, so the visitor keeps what was on the page.

### `lead` And `claim`

```json
{"index": 1, "text": "Winter is probably the best time to climb there",
 "cite": {"passage_id": "5e0c...", "start": 0, "end": 30, "quote": "The best time to climb is prob"}}
```

```json
{"place_id": "wv-36133", "need_id": "climbing", "kind": "support",
 "text": "Bolts rust near the sea.",
 "cite": {"passage_id": "77ab...", "start": 90, "end": 128, "quote": "..."}}
```

- **A cite's offsets count Unicode code points**, as Python's `text[start:end]` does, and `end` is
  exclusive. `text[start:end] == quote` must be true.
- `cite` may be `null` in a `lead` that states no fact, never in a `claim`.
- `kind` is `support` or `caution`. `need_id` is one of `needs`, and `place_id` one of `places`.
- **Send only what has passed the citation check.** Nothing can be taken back.

### `mode`

```json
{"mode": "search_only", "reason": "model_unavailable", "resets_at": null}
```

The model failed, or the budget ran out, after `mode: "written"` was sent. The page drops what
was written and shows the search results. Same rules for `reason` and `resets_at` as in `start`.
Then send `done`.

If writing fails **before** `places`, send `places` first, then `mode`, then `done`.

### `done`

```json
{
  "outcome": "answered",
  "not_checked": "Flight prices are not in these sources, so the $1,500 limit is not checked.",
  "versions": {"prompt_version": "1-4be1c02a", "model": "qwen3.5:4b", "index_version": 1},
  "left_out": []
}
```

| Field | Rule |
| --- | --- |
| `outcome` | `answered` after `places`. `no_information` when no passage was good enough: without `places` (`candidates` may have come), or, in a written answer, after `places` when too little of what the model wrote passed the check. Then there is no `lead` or `claim` |
| `decline_reason` | With `no_information`, one of the [reasons](#why-there-is-no-good-information). Otherwise `null` |
| `suggested_question` | With `unknown_place`, the question with its one misspelled place name put right, or `null`. Go drops one that could not be asked as it is |
| `not_checked` | A sentence for the visitor, in both modes. With `answered`, what the sources could not decide, or `null`. With `no_information`, why |
| `versions` | What made the answer. `prompt_version` and `model` are `null` in search-only mode. **All three are needed for the answer to be cached** |
| `left_out` | Stages that the search went on without, because they were [slow or failed](answering.md#when-a-part-of-the-search-is-slow): `words`, `vectors`, `rerank`. New on 25 December 2026; missing means none |

**What Go makes of `left_out`:** with `words` or `vectors` in it the answer is `partial` for the visitor and is not cached.
`rerank` alone only changes the order a little, so nobody is told.

An `answered` written answer needs at least one `lead` or `claim`. When the model wrote and too little
of it is true, end with `no_information`. When it could not write, send `mode` before `done`.

### Why There Is No Good Information

`live_information`, `personal_advice`, `not_travel`, `impossible`, `too_vague`, `unknown_place`, `limits_not_met`,
`not_in_guide`, and `not_supported`. The last is the only one after `places`. Go passes a reason that it
does not know on as `null`; the sentence in `not_checked` still says why.

**Places without a claim are not listed.** Whoever holds the claims can see which places have none, also
in answers that were stored before anybody asked.

### `error`

```json
{"code": "search_unavailable"}
```

`search_unavailable`, `timeout`, or `internal`. Use it only when search itself fails after
`start`, and there is nothing to show. `timeout` means that the search took too long: the visitor is told so and may
[try again for free](public-api.md#when-nothing-could-be-shown). A `504` before the stream means the same. After `places`, prefer `mode` and `done`; Go treats an `error` there the same way.

### Which Reason

`Unavailable.reason` from the [model interface](model-interface.md#what-the-visitor-sees):

| Python | Contract |
| --- | --- |
| `budget_exhausted` | `daily_limit`, with its `resets_at` |
| Every other one | `model_unavailable` |

## All Endings

| What happened | Events |
| --- | --- |
| Written answer | `start` written, `candidates`, `places`, `lead`..., `claim`..., `done` answered |
| No model configured | `start` search_only `model_unavailable`, `places`, `done` answered |
| Daily budget used up | `start` search_only `daily_limit`, `places`, `done` answered |
| Visitor's own number used up (`write: false`) | `start` search_only `null`, `places`, `done` answered |
| Model fails while it chooses | `start` written, `candidates`, `places`, `mode` `model_unavailable`, `done` answered |
| None of the candidates answers it | `start` written, `candidates`, `done` no_information |
| Model fails midway | `start` written, `candidates`, `places`, `lead`..., `mode` `model_unavailable`, `done` answered |
| No good information | `start` in either mode, `done` no_information |
| Too little of the text is true | `start` written, `candidates`, `places`, `done` no_information, `not_supported` |
| Word or vector search is slow or fails, and the other one works | As above, with `left_out` in `done` |
| Search fails after the start | `start`, `error` |

## What Go Does When The Contract Is Broken

A broken contract is a bug, so Go logs it as an error. The visitor gets what is safe to show:

| What | Before `candidates` or `places` was passed on | After it |
| --- | --- | --- |
| Cut stream, silence, time limit, broken JSON, unknown event, wrong order | An error with a retry | Search results: the written text is dropped |
| A quote that is not at its offsets, or an unknown passage, place, or need | | The same |
| Wrong offsets in a `match` | The passage is shown without a marker | |

Such an answer is never cached.

## `GET /v3/answers/version`

What would write the next answer. It must be fast and must not touch the model or the database.

```json
{"prompt_version": "1-4be1c02a", "model": "qwen3.5:4b", "index_version": 1}
```

- **Without a model** (`ANSWER_MODEL_PROVIDER=none`) both are `null`.
- **An answer with several prompts** needs one string that changes when any of them does, such as
  `read-1-4be1c02a+write-3-9f00aa12`.
- The values must equal those in `done.versions`. `index_version` is not read here: Go reads the
  active one from the database.

Go asks at most every 30 seconds and shows a cached answer only when prompt, model, and index are
still the same. When the service is down, the last version it named still counts.

## Example In Full

```text
event: start
data: {"mode":"written","reason":null,"resets_at":null,"month":null,"phrases":[],"needs":[{"id":"food","label":"Good food","kind":"guide"}]}

event: places
data: {"places":[{"place_id":"wv-19798","matches":[{"passage_id":"p1"}]}],"passages":[{"id":"p1","source":"wikivoyage","place_id":"wv-19798","section_path":"Eat","text":"Grilled sardines are everywhere in June."}]}

: keep-alive

event: lead
data: {"index":0,"text":"Lisbon fits best.","cite":null}

event: claim
data: {"place_id":"wv-19798","need_id":"food","kind":"support","text":"Sardines are grilled all over town in June.","cite":{"passage_id":"p1","start":0,"end":39,"quote":"Grilled sardines are everywhere in June"}}

event: done
data: {"outcome":"answered","not_checked":null,"versions":{"prompt_version":"1-4be1c02a","model":"qwen3.5:4b","index_version":1}}

```
