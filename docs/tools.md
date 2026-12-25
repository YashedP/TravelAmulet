---
title: "Climate and advisory tools"
description: "Where the weather and safety facts come from, and what happens when they are missing"
order: 8
---

# Climate And Advisory Tools

Two facts about a place do not come from Wikivoyage: its typical weather, and what the US
State Department says about its country. `ai/src/travelamulet_ai/tools/` reads both, keeps
them in PostgreSQL, and offers them to the model and to the website.

**The rule for both:** a result is `ok` with data, or `unavailable` with a reason and a
sentence that says so. A failure never becomes a number, a level, or silence.

## Climate

For each month: the average daytime high, the average night low, and the number of wet days.

| | |
| --- | --- |
| Source | [Open-Meteo's historical weather API](https://open-meteo.com/en/docs/historical-weather-api): weather models fitted to observations, on a grid of about 9 km. No key |
| Years | 2021 to 2025, five whole years |
| Wet day | At least 1.0 mm of rain, melted snow included: the World Meteorological Organization's threshold |
| High, low | The mean of each day's highest and lowest temperature, by the place's own clock |
| Kept as | Celsius in `place_climates.months`. Replies carry Fahrenheit too |

**Why five years.** Ten would steady the averages a little: with random years, the error
shrinks by about 30%. They also cost twice as much of the free allowance. For choosing
between destinations, a degree does not matter: for Kalymnos, no month differed by more than
1.0 °C or 2 wet days between five and ten years. The usual climate normal is thirty years,
which would describe a cooler world than the visitor will meet.

**Known weakness: too many wet days in the wet tropics.** The numbers come from a weather
model, and such models spread rain over more days than a rain gauge counts. Bangkok gets
29 wet days in July here; published counts range from 13 to 23, depending on the source. The
order of the months is right, and temperatures are not affected. Read "29" as "most days".

**When a month has under 95% of its days,** the whole reply is refused.

### The Spot

A town, district, or park is read at its own coordinates. For a **country or region** the
middle of the map is often a desert or a mountain, so the numbers come from a town:

1. The town below it that Wikivoyage writes the most about, its districts included. That is
   Paris for France, Sydney for Australia, and Bangkok for Thailand.
2. Without such a town, the place's own coordinates (Singapore, Monaco).
3. Without those, the climate is unknown. So it is for continents, topics, and itineraries.

`at` names the spot, and the website shows it. It is null for a town. `SPOT_OVERRIDES` in
`climate.py` corrects the rule where it goes wrong: for the United States it chose Buffalo,
whose guide is longer than New York's.

One town does not describe a large country, and the longest guide is not always the most
visited town: India is read at Kolkata. The name beside the numbers keeps that honest.

### Free Limits

Open-Meteo allows 600 calls a minute, 5,000 an hour, and 10,000 a day for each address, for
[non-commercial use](https://open-meteo.com/en/terms). It counts a request as
(days / 14) x (variables / 10) calls. **One place is one request and 40 calls**, so a day
allows about 250 new places, and all 31,000 places with coordinates would take four months.
So a place is read after someone first asks for it, and never again.

- Our own counter in `daily_usage` stops at 9,000 calls.
- After an error nothing is sent for 30 seconds, and for 10 minutes after a limit.
- A spot whose coordinates moved by more than 0.1° is read again.

### Nobody Waits For It

An answer once waited up to 3 seconds for Open-Meteo. Now a visitor gets what is stored, or at once
the reason `pending`, and the place goes on a list, the table `climate_requests`. The website shows
such a place without its climate, and a later visit finds it.

- **Each copy of the AI service reads the list** in the background, one place every 8 seconds. After a burst of
  new places the last one can take some minutes.
- **No place is read twice.** It is on the list once, and whoever takes it has it alone for a minute. A copy
  that ends meanwhile leaves the request, and another takes it after that minute. A country asks for its town and copies the result.
- **The limits hold across copies:** the counter for the day, and another of 4,500 calls an hour. At most
  200 places wait, about what a day allows. The next ones hear `source_limit`.
- **When the day's allowance is used up,** the reason is `daily_limit` and not `pending`, and `retry_at` is the next
  midnight UTC. The place stays on the list. Our own counter knows it, and when Open-Meteo itself refuses for the day,
  the counter is set to its limit, so every copy knows. A refusal in the first five minutes
  of a day is about yesterday and does not count. The first place can take 10 to 20 minutes after midnight, because the
  reader rests for ten after each limit.
- **A failed place** is tried again after 1, 4, 16, 64, and 256 minutes, and dropped after a day.
- **The price:** a question such as "warm in January" cannot check a place that nobody asked about before.
  The answer then says that the usual weather is not known for it.

**Credit is required.** The data is under CC BY 4.0: wherever the numbers are shown,
the page must name and link Open-Meteo. Ads or subscriptions on the site would need a paid
plan.

## US Travel Advisory

The level (1 to 4), the cause in a few words, the plain text, the link, and the date, from the
State Department's [public feed](https://cadataapi.state.gov/api/TravelAdvisories).

A CronJob (`deploy/base/advisory-refresh.yaml`) reads the feed every six hours into
`travel_advisories`. Visitors only read the table and never wait for the department.

### Matching Countries

The feed's country codes are unusable: Gaza and the West Bank carry Israel's, and
Bonaire and Saba share one. The match is by name, after removing accents, hyphens, and a
leading "the". Eleven names differ and are listed in `state_department.py`, such as Burma
for Myanmar and Naoero for Nauru.

- **A name that is new** is reported and not guessed. A similar name can be another country:
  Niger and Nigeria, or two Congos.
- **The same country twice** (Tonga): the newer entry.
- **Two entries for one article** (the two sides of Saint Martin): the stricter one.
- **Parts of a country:** Bethlehem gets the West Bank's advisory. The article about the
  Palestinian territories as a whole gets the stricter of Gaza's and the West Bank's.
- **The United States and its territories** have none, with the reason `domestic`.
- **No entry under the name** is `none_found`, with the sentence that this does not mean safe.
  We do not borrow another country's: Georgia is level 1, while its text says not to travel
  to Abkhazia.

On 23 December 2026 all 218 entries of the feed were read. 217 matched, and the last one, an
old entry about four islands that have newer ones, is skipped on purpose. They cover 216
countries and areas, and every place with a country outside the United States except 131 of
23,634. The 26 countries and territories without an advisory are listed in
`tests/test_advisory.py`, among them Monaco, San Marino, Gibraltar, and the Faroe Islands.

### Age

`checked_at` is when the feed last contained the entry, `age_hours` the time since then, and
`stale` is true after 72 hours, twelve missed refreshes. A refresh is one transaction and is
refused when the feed is unreachable, has another form, or matches under 150 countries. The
old rows then stay and grow older. So does the row of a country that leaves the feed.

**The date:** the feed writes midnight UTC as the evening before in Washington.
`2026-07-06T20:00:00-04:00` is 7 July on the department's page. Replies are in UTC, where the
date is right. Do not convert it to another zone before showing it.

**The cause** is the end of the first sentence, "due to ...". It is null at level 1 and when
the text has no such sentence, as for Liberia and Mali.

## For The Model

`Toolbox.definitions` holds the names, descriptions, and strict JSON schemas, and
`Toolbox.run(call)` returns JSON text for the model:

| Tool | Arguments |
| --- | --- |
| `get_climate` | `place_id`, and `month` (1 to 12, or null for the whole year) |
| `get_travel_advisory` | `place_id` |

The arguments come from a model, so they are validated. A wrong tool name, month, or extra
field is answered with an error the model can read. The advisory's text is cut to 1,500
characters. Each call has a span `execute_tool NAME` and counts in
`gen_ai.execute_tool.duration`.

## Over HTTP

For the website's place pages, reached only by the Go API:

| Path | Reply |
| --- | --- |
| `GET /v1/places/{id}/climate` | `{"status", "climate", "reason", "message", "retry_at"}` |
| `GET /v1/places/{id}/advisory` | `{"status", "advisory", "reason", "message"}` |

`id` is the one in `places`, such as `wv-19798`. 200 also means "there is none", with the
reason. 202 is a climate that nobody has read yet (`pending`, or `daily_limit` with `retry_at`). 404 is an unknown place, and 503 a
failure that can pass, with `Retry-After`.

## What The Visitor Sees

| Failure | Climate | Advisory |
| --- | --- | --- |
| The source is down, slow, or over its limit | Stored places are unaffected. A new one says that its climate is unknown and stays on the list. When the day is used up, the API says [until when](public-api.md#places) | The last copy, with its age |
| The source sends nonsense | Unknown; nothing is stored | The last copy, with its age |
| The database is down | Unknown | Unknown |
| There is no such fact | Unknown: not one spot on the map | "No advisory was found", never "safe" |

## Commands

```bash
cd ai && export DATABASE_URL=postgres://USER:PASSWORD@localhost:5432/DATABASE
uv run python -m travelamulet_ai.tools.backfill climate               # dry run
uv run python -m travelamulet_ai.tools.backfill climate --apply       # 200 countries, 1.8 h
uv run python -m travelamulet_ai.tools.backfill climate --place wv-19798 --apply
uv run python -m travelamulet_ai.tools.backfill advisories --apply    # what the CronJob runs

kubectl -n travelamulet create job --from=cronjob/advisory-refresh advisory-refresh-now
```

The climate command waits 32 seconds between places to stay under the hourly limit. It skips
what is stored, so it can be stopped and repeated. To read other years, change them in
`open_meteo.py` and delete the rows of `place_climates`.

| Setting | Default | Meaning |
| --- | --- | --- |
| `DATABASE_URL` | empty | Without it both tools answer `storage_unavailable` |
| `OPEN_METEO_URL` | the public address | |
| `OPEN_METEO_DAILY_CALLS` | `9000` | Our own limit, below Open-Meteo's 10,000 |
| `CLIMATE_TIMEOUT_SECONDS` | `30` | For one request. Nobody waits for it, and the slowest took 14 s |
| `ADVISORY_URL` | the public address | |
| `ADVISORY_STALE_HOURS` | `72` | |

## Measured

On 23 December 2026, against a local PostgreSQL with all of Wikivoyage.

| Climate of every country | |
| --- | --- |
| Countries with a climate | 220 of 221. The last one, a group of scattered islands, has no coordinates |
| Places filled | 431: a country's town is stored too |
| Read at a town, at its own coordinates | 210 and 10 |
| Requests | 222, one of which failed and worked when repeated |
| Counted by Open-Meteo's formula | 8,880 calls, 89% of a day's free allowance. No request was refused |
| Time for each place | 1.2 s in the middle, 13.7 s at most |
| Time for all, with the pauses | 2 h 4 min |

| Advisories | |
| --- | --- |
| Reading, matching, and storing the feed | 2.5 s and 64 MB of memory |
| The same as a job in the cluster | 9 s |

## When I Would Not Build This

- **With a budget,** I would buy climate normals or load a gridded data set once. Reading
  five years of days to keep 36 numbers makes sense only because it is free.
- **For weather next week** this is the wrong tool. It describes typical years, and a trip
  within ten days needs a forecast.
- **With one or two facts for each place,** I would write them into the passages when they are
  loaded, without any tools. A tool pays off when the model has to choose what to ask for.
- **If the advisory were the product** and not a line on a page, a job every six hours and a
  match by name would be too weak. I would watch for unmatched names with an alert and have a
  person check every change of level.
