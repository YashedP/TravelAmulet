---
title: "Public API"
description: "What the website asks for: questions, places, changes, and saved trips"
order: 10
---

# Public API

The routes behind the website. Fields and types are in the API reference
(`docs/session_swagger.yaml`); this page says how the routes behave and why.
[Internal API](internal-api.md) is the other half: what the Go API asks of the AI service.

## Words

| Word | Meaning |
| --- | --- |
| Visitor | Whoever asks, signed in or not. Counted by address |
| Answer | The result of one question: ranked places, and a text when the model wrote one |
| Written, search only | With a text by the model, or only what search found |
| Trip | A copy of a written answer that a user keeps |
| Slug | A place's page address, such as `lisbon`. The website calls it `id` |

## Who May Do What

| Routes | Trust |
| --- | --- |
| `GET /v1/places/featured`, `GET /v1/places/{id}`, `GET /v1/changes`, `GET /v1/answers/{id}`, `GET /v1/answers/example` | Anybody |
| `POST /v1/answers` | Anybody, with a CSRF token and within the limits |
| `GET /v1/trips`, `GET /v1/trips/{id}` | The owner's session, or an API key with `trips:read` |
| `POST /v1/trips`, `PATCH` and `DELETE /v1/trips/{id}`, `POST /v1/trips/{id}/restore` | The owner's session with a CSRF token, or an API key with `trips:write` |

They need PostgreSQL. With SQLite they answer `503 search_unavailable`.

## Asking

`POST /v1/answers` replies with server-sent events: `answer`, `candidates`, `places`, `lead`..., `claim`...,
and `done`. `candidates` comes only while a model is choosing: [below](#candidates).
`mode` before `done` means that the model failed and that the written text is gone.
`error` ends the stream instead of `done`: [nothing could be shown](#when-nothing-could-be-shown).

**`done` says how it ended:**

| `outcome` | `decline_reason` | `not_checked` | Places |
| --- | --- | --- | --- |
| `answered` | `null` | What the sources could not decide, or `null` | 1 to 5 |
| `no_information` | Why, as a category: [the list](internal-api.md#why-there-is-no-good-information) | The same as a sentence | None in the stream. After `candidates`, those are the `places` of the stored answer |
| `no_information` | `not_supported`: the model wrote, and too little of it was true | The same | 1 to 5, found by search and not confirmed |

- **Show the sentence, and use the category** only to offer something fitting. A new category may
  appear, and it is `null` when it is not known.
- **`suggested_question`** comes with `unknown_place` when one place name looks misspelled: the same question with
  that name put right. Offer it, and do not ask it by yourself. Otherwise it is `null`.
- **A place in a written answer without any claim** has nothing said about it. Compare `places` with
  `claims`, and show such places last or smaller.
- **`decline_reason`, `not_checked` in search-only mode, and places with `no_information`** are new on
  24 December 2026. Answers and trips stored before do not have the field, and a missing field means
  `null`. They were not deleted: everything they do hold still means the same.

| Reply | When |
| --- | --- |
| `422 validation_error`, with `fields.question` | Empty, over 400 characters, or with control characters |
| `429 rate_limited`, with `Retry-After` | Too many questions in a short time |
| `503 search_timeout`, `503 search_unavailable`, with `Retry-After` | [Nothing could be shown](#when-nothing-could-be-shown), and nothing was sent yet |
| `200` with `mode: "search_only"` | No written answer: `model_unavailable`, `daily_limit`, or `visitor_limit` |

**An answer without the model is not an error.** It is search results, and today every answer is.

**`partial` in `done`** is `true` when word search or vector search was too slow or failed, and the other one found the
places alone. They are real results, and asking again may find better ones. Say so in a quiet line and offer it.
With `no_information` it matters more: the part that is missing may have found something. Such an answer is not cached. The
field is new on 25 December 2026, and missing means `false`.

### When Nothing Could Be Shown

The event `error`, or a `503` when nothing was sent yet:

```json
{"code": "search_timeout", "title": "Search took too long", "status": 503, "counted": false}
```

| `code` | What happened | Say |
| --- | --- | --- |
| `search_timeout` | The search took too long | "The search took too long." The same question often works at once |
| `search_unavailable` | Search does not work | "Search does not work right now." |
| `internal_error`, and any other | A fault of ours | "Something went wrong on our side." |

- **It is not the visitor's connection.** Say that only when the stream ends without `done` or `error`, or the request itself fails.
- **The question is given back.** A question that ended without places by our fault does not count, so one more try is free,
  also for a visitor who had just one question left. `counted` in the event says whether that was so. In the `503` it follows the same rule and is not said.
- **At most one a minute.** That is how often a question becomes free anyway. Without that limit, somebody with a question
  that always fails could ask it without end, and such questions are the dearest. A second failure within the minute has `counted: true`.
- **Offer a button, and do not try again by yourself.** When the service is slow for everybody, automatic repeats double its work.
- **"No good information" counts.** It is an answer.
- **A connection that breaks counts too.** From here it looks the same as a visitor who left.

### Candidates

Choosing takes the model many seconds: with a local model, half of all answers waited 24 seconds for `places`, and
search needs 1.5 of them. So when `mode` is `written`, `candidates` may come once before `places`, in the same
form: up to five places in the order of search, with their passages, climates, and advisories. Nobody has judged them yet.

| Then comes | It means |
| --- | --- |
| `places` | The choice, which replaces the candidates. Usually some of them, **but not always**: the model chooses from up to ten places, and only the first five are shown |
| `places`, `mode`, `done` | The model failed, or the connection to it broke. The places are search results |
| `done` with `no_information` and no `places` | None of them answers the question. A reload shows them as `places`, and so does the cache |
| `error` | Cannot follow `candidates` |

An answer without them is complete too: search-only and cached answers never send them, and neither does an answer whose candidates
could not be prepared.

### Limits

| Limit | Default | Over it |
| --- | --- | --- |
| Questions in a short time | 10 at once, then one a minute | `429` |
| Written answers for each visitor and UTC day | 20 | Search results, `visitor_limit` |
| Written answers for everybody | In the AI service: [the daily limit](model-interface.md#the-daily-limit) | Search results, `daily_limit` |

- **Counted in PostgreSQL**, because two copies of the API with counters in memory would allow
  twice as much. It costs one short write for each question, which is nothing beside a search.
  The other limits (sign-in, API keys) are still in memory.
- **One time for each visitor** instead of a list of requests: the moment when the whole allowance
  is free again. A question moves it by one minute. The database's clock decides, so copies with
  different clocks agree. Questions that arrive together take turns on the row.
- **A visitor is an address**, or a whole /64 network with IPv6, because one household gets all of
  it. An account does not raise the limit: accounts are free, and a limit for each would be none.
  People behind one address share its allowance.
- **Addresses are not stored.** The key is a hash with a secret key. The row goes within an hour of
  the visitor's allowance being full; a day's count after two days.
- An answer that the model did not write is given back to the visitor's day.

### The Cache

The same question within 24 hours gets the same answer, without the AI service, as the same
events, with `cached: true` in `answer` and the first answer's `id` and wording.

- **The same question** means the same letters after ignoring case, spacing, and the punctuation at
  the end. The question holds all limits, such as the month and the budget. A reworded question is
  a new one: guessing that two sentences mean the same can answer the wrong one.
- **Only full answers:** written by the model, not interrupted, and with every climate and advisory
  read. Search results are never cached, and neither is `not_supported`: another try may find words that hold.
- **A new prompt, model, or index version** makes the old answers useless at once for the index,
  and within 30 seconds for the prompt and model.
- A cached answer counts as a question and not as a written answer.
- Two visitors who ask the same new question at the same moment both start the model.

Finished answers can be read at `GET /v1/answers/{id}` for 72 hours. The id is random, and whoever
has it can read the answer, so links can be shared. A stream that breaks off leaves no answer,
because the AI service stops when the visitor leaves.

**`expires_at`**, in the event `answer` and in what is read by id, says until when. For a cached answer it is that
of the stored one. It is no part of the answer, so a saved trip does not have it.

### The Example

`GET /v1/answers/example` is the one answer on the home page: real, whole, and in the form of any other answer,
with `generated_at`. Before the first one it is `404 example_not_ready`. Browsers and caches keep it for 5 minutes.

- **Made anew once a day** by the API itself, with the same code that answers visitors, but outside all of their
  limits. Several copies of the API share one row in `example_answer`, so only one of them does it.
- **Three questions** in `internal/service/example_answer.go` are tried in turn until one gives at least three
  places that have a quote, or a claim.
- **The old one stays** when nothing good comes, when a climate is still missing, and when search results
  would replace a written answer. After seven days a lesser answer is better than an old one.
- **It costs at most one written answer a day** of [the daily limit](model-interface.md#the-daily-limit). After a try that used
  the model, the next one is a day later, whatever came out.
- **It does not expire** while it is the example: each cleanup first moves its end forward. Afterwards it can be
  read for another 72 hours, for pages that still link to it.

### Streaming

Nothing between the AI service and the browser may collect events.

| Where | What makes it stream |
| --- | --- |
| Go API | Flushes each event. A comment line every 10 seconds. The server's 30-second limit for a reply is replaced by 15 seconds for each write |
| Traefik | Passes `text/event-stream` on at once |
| Cloudflare Tunnel | `cloudflared` flushes `text/event-stream` at once |
| Cloudflare | `cache-control: no-store, no-transform` keeps it from storing and compressing |

**Measured** on 23 December 2026 through the public address, with search results and gzip and brotli
offered: `answer` arrived after 0.15 s and `places` after 4.25 s. A buffer would have delivered both
at the end. Cloudflare removes `x-accel-buffering` and compresses nothing.
When a visitor left after the first line, the API's request ended at once.

A deploy gives running answers 10 seconds to end. After that the connection breaks and the
visitor has to ask again.

## Places

**The slug** is a column of `places`, made from the title when the loader inserts the row:
`Tromsø` is `tromso`, and `Georgia (country)` is `georgia-country`. When it is taken, the page
number is added. It never changes afterwards, so a link survives a rename. The database makes it,
because two programs write places and only one rule must exist.

| Website | Wikivoyage |
| --- | --- |
| `town` | city, district, park |
| `region`, `country` | the same |
| No page, `404` | continent, itinerary, topic, other |

- `region` is the article one step up when that is a region, or the town of a district. It is
  `null` for a country.
- `climate_status` and `advisory_status` say why something is missing. `none_found` does not mean
  safe, and `unavailable` can pass. A climate that nobody has read yet is `unavailable` too: it is
  [read in the background](tools.md#nobody-waits-for-it).
- **`climate_reason`** says what to expect of a climate that is `unavailable`. It is `null` with every other status, and
  missing in trips saved before 25 December 2026.

  | `climate_reason` | It means | `climate_retry_at` |
  | --- | --- | --- |
  | `queued` | It is on the list. A visit a minute later usually finds it. It takes longer after a failure, many requests at once, or midnight | `null` |
  | `daily_limit` | The source's free allowance for today is used up. Do not expect it before `climate_retry_at` | The next midnight UTC, such as `2026-12-26T00:00:00Z` |
  | `failed` | Something on our side failed, or too many places wait. Promise nothing | `null` |

  Treat a value you do not know like `failed`. In an answer or a trip, both fields are from when it was written.
- `climate.source` must be shown and linked next to the numbers: the licence asks for it.
- **Passages:** up to 12. The introduction, what the answer cites, one from each useful section, and
  then more of them.
- **`inside`:** up to six places directly below this one that have a page: those with a stored climate first,
  and then those with the most passages. `[]` when there are none.
- **Kept by browsers and caches** for 5 minutes, with an `ETag`. Not with `answer`, and not while a
  climate or advisory is `unavailable`. These routes set no cookie, because a cache would give one
  visitor's CSRF token to others.

**Too many readers at once.** A request that gets no database connection within a second is answered
with `503 server_busy` and `Retry-After: 2`, on every route.

`GET /v1/places/featured` is a fixed list in `internal/service/place.go`.

## Recently Changed

`GET /v1/changes` lists edits, moves, and restores of the articles, newest first. A change appears
when search knows the new text, usually minutes after the edit. [Live updates](live-updates.md)
explains how it gets here.

- **`id`** is opaque. `url` leads to what the edit changed, or to the log entry of a move or restore.
- **`bytes`** is the change of the page's size in bytes, and `null` for a move or restore.
- **`searchable_at`** is when search knew the change. Less `edited_at`, which has whole seconds, it is the delay. It is
  `null` for what did not come from the live feed: before `complete_since`, the stored time is that of a load.
- **`bot`** is `true` when the feed marked the edit as a bot's, or when its summary names InternetArchiveBot, which
  checks links and is not always marked. It is `null` for most changes stored before 25 December 2026, when the flag was
  not kept yet: nobody knows.
- **`section`** is the section that the editor chose to edit.
- **`note`** is the editor's own summary, cleaned: plain text on one line, at most 200 characters, with
  no markup, link, or address. It is `null` when there was none, when the editor was not signed in, or
  when it names an account. [The exact rules](live-updates.md#an-edits-summary). It is still a stranger's
  text: **show it as text and never as HTML, and never give it to a model.**
- **The article's name and page address** are today's, also for a change before a rename.
- **Deleted articles** and pages that are not articles are left out.
- Changes are kept for 90 days.
- **`complete_since`** is from when on every edit is listed: the first one that came from the live feed,
  on 23 December 2026. What is older is a selection. The list was filled with the 500 newest articles
  of the full load at the start, for which `bytes`, `section`, and `note` are `null`, and the edits of
  1 to 23 December were [caught up](live-updates.md#closing-a-gap) without being listed. After 90 days it
  is the oldest edit that is kept. It is `null` while there is no live edit.
- **It does not know of a later hole.** After an outage of over a week, a catch-up brings the articles up to
  date and lists none of their edits. Then this field promises too much for that time.

## Trips

- **A trip is a copy** of the answer's JSON, character for character, with the prompt, model, and
  index version that made it. It does not change when the guide, the climate, or the advisory does.
- `POST /v1/trips` returns `201`, or `200` when the user has saved that answer already. Search
  results are refused with `409 answer_not_written`.
- 100 trips for each user, then `409 trip_limit_reached`.
- `DELETE` can be undone for 10 minutes with `/restore`. Then the row is deleted.
- Another user's trip is `404 trip_not_found`, the same as one that does not exist.

### Signing In To Save

Signing in with Google or GitHub leaves the site, so the answer that a visitor wants to keep travels with it:

1. The website links to `GET /auth/google?save=ANSWER_ID`, or `/auth/github?save=ANSWER_ID`.
2. The id waits in the encrypted sign-in state. The provider does not see it, and nobody can read it in the cookie.
3. The visitor comes back to `/auth/complete` on the website, with `save` as the last parameter:

| How it ended | Address |
| --- | --- |
| Signed in, with a new account or an old one | `/auth/complete?auth=oauth&save=ANSWER_ID` |
| Not signed in: cancelled, refused, expired, or failed | `/auth/complete?auth_error=CODE&save=ANSWER_ID` |

- **The API saves nothing here.** The website does, with `POST /v1/trips`, as after a sign-in by email. After an
  error nothing was saved, and `save` lets the page say so and offer another try.
- **Only an answer's id is taken:** one UUID with its dashes, 36 characters. Anything else is ignored, and the sign-in
  goes on without `save`. The address always begins with `FRONTEND_URL`.
- **`save` is missing** when none was sent, or when the state cookie is gone, too old for the browser, or not ours.
- **Without a redirect to `/auth/complete`:** too many tries are a `429`, and somebody who is signed in already is sent
  to the website's app page. The website offers these links to signed-out visitors only.
- Connecting an account and confirming one's identity have no `save`.

## Cleaning Up

The API itself deletes expired answers, old counters, and deleted trips, at its start and every
hour. Several copies may do it at once.

## Telemetry

| Metric | Labels |
| --- | --- |
| `travelamulet.answers`, `travelamulet.answer.duration` | `mode`, `outcome`, `reason`, `cache`, `failure`, `partial` |
| `travelamulet.answer.time_to_places`, `travelamulet.answer.time_to_candidates`, `travelamulet.answer.time_to_first_places` | none. The last one is [the target's](reliability.md#written-answers-and-the-3-seconds) |
| `travelamulet.answer.cache` | `result`: `hit` or `miss` |
| `travelamulet.answer.example` | `result`: `replaced`, `kept`, or `none` |
| `travelamulet.answer.limited` | `limit`: `rate` or `visitor_daily` |
| `travelamulet.trips` | `action` |

`outcome` is `answered`, `no_information`, `failed`, or `cancelled` when the visitor left. `failure` is `timeout`,
`search_unavailable`, `internal`, or `none`. The target for answers counts every `failed` one, also a question that got no further than its limit. The span
`answer question` holds the same facts and the answer's id. The trace continues in the AI service.

**Questions are in no log, label, or span.** `ASK_DEBUG_TRACE_QUESTIONS=true` puts them on the
span, for a developer's machine; production refuses to start with it.

## When I Would Not Build This

- **The cache** pays off when a written answer costs money and seconds, and when people ask the
  same thing: the examples on the home page, or a link that spreads. If the hit rate stays near
  zero, remove it. The answers are needed anyway for reloads and trips.
- **Limits in PostgreSQL** are wrong for thousands of requests a second. Then I would use Redis.
- **With one copy of the API for good,** a counter in memory is enough, and it forgets everything
  at each deploy.
- **Server-sent events** are wrong when the visitor has to talk back during an answer. Then I would
  use a WebSocket.
