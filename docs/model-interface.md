---
title: "Model interface"
description: "How the AI service calls a language model, and what happens when it cannot"
order: 7
---

# Model Interface

`ai/src/travelamulet_ai/llm/` is the only place that calls a language model. The rest of
the service asks a `ModelClient` and gets a reply or an `Unavailable` with a reason. No
failure of a provider is raised as an exception, so there is one fallback for all of
them: show the search results without written text.

[Answering](answering.md) explains who calls it, and for what.

## Use

```python
client = ModelClient.from_settings(ModelSettings(), tracer_provider, meter_provider)
request = Request(load_prompt("model_check", 1), [User("Where in February?")])

await client.generate(request)            # Completion | Unavailable
await client.structured(request, Wish)    # Structured[Wish] | Unavailable
async for event in client.stream(request):  # str, str, ..., then Completion | Unavailable
    ...
```

- **Tool calls** come back in `Completion.tool_calls` with the arguments as the model wrote
  them. The interface never runs a tool. The caller runs what it allows, for example with
  [`Toolbox.run`](tools.md#for-the-model), and sends the history on:
  `[*turns, completion, ToolOutput(call.id, output)]`.
- **Several calls for one answer:** set `starts_answer=False` from the second one on, so
  that one answer counts once against the daily number.
- **Streaming:** wrap the generator in `contextlib.aclosing`, so that a visitor who leaves
  ends the request to the provider too.

## Providers

`ANSWER_MODEL_PROVIDER` chooses one:

| Value | What it is |
| --- | --- |
| `none` | No model. The default, and what is deployed until launch |
| `local` | An OpenAI-compatible server, such as Ollama on a developer's Mac |
| `openai` | OpenAI. Not tried live yet: [`launch-checklist.md`](launch-checklist.md) |

`local` and `openai` are the same class. Both use OpenAI's Responses API through the
official SDK; Ollama serves that API too. Development therefore runs the code that
production runs, down to the parsing of the stream. The two differ in three points: the
address, the key, and that a local model gets the JSON schema in its instructions as well.
Ollama uses the schema only to restrict the output, so the model never sees the field
descriptions. In our test of five questions that made `qwen3.5:4b` miss every month that was
named; with the schema in the instructions it read all fields right.

`FakeProvider` in `llm/fake.py` replays scripted replies, with delays, errors, broken JSON,
and streams that end in the middle. Tests of other modules can use it as well.

## Safeguards

| Safeguard | Why it exists |
| --- | --- |
| **One time limit** for a call with its retries and repair | A visitor waits for the whole, not for one attempt. A timeout is not retried, because the time is used up |
| **Retries** only after rate limits, server errors, and broken connections, with random waits | Other errors fail again. The random part keeps callers that failed together from returning together |
| **No retry after the first shown word** | A second attempt would write another text below the first |
| **Circuit breaker**: 5 failures in a row, then no calls for 30 s, then one trial call | In an outage visitors get the search page at once instead of after the time limit |
| **Errors about one request do not count** for the breaker | Otherwise a few strange questions would switch the model off for everyone |
| **Daily limit** on answers and on money | A public page can be abused, and a bug can loop. This is the limit we control; the monthly limit at OpenAI is the second one |
| **One repair** of structured output | Shows the model what was wrong. A second repair rarely helps and always costs |
| **Prompts and replies are not logged** | Visitors write personal things. `ANSWER_DEBUG_LOG_CONTENT` logs them on a developer's machine and refuses to start in production |

The breaker is in memory, one for each copy of the service. A copy with a broken network
then does not stop the healthy one, and a fresh copy learns the state within five calls.

### The Daily Limit

Two rows a day in `daily_usage`, one for answers and one for money in billionths of a
dollar. Before each request to the provider, one transaction takes one answer and the
**worst case** cost: one token for each byte sent, plus all allowed output tokens. If either
row would pass its limit, neither changes and nothing is sent. After the reply the
difference is given back. The row lock makes two copies of the service take turns, so the
limit holds however many visitors ask at once.

- **A process that dies** between the two steps leaves the worst case counted.
- **A timeout or a cut stream** does too: the provider may charge for what we never got.
- **A failed call** gives its answer back, so an outage does not use up the day.
- **If the database does not answer,** the model is not asked.
- The day changes at midnight UTC. `resets_at` says when.

The tokens of images or hosted tools are not covered. This service uses neither.

## What The Visitor Sees

| Reason | When | The visitor sees |
| --- | --- | --- |
| `no_model` | The provider is `none` | Search results, no written text |
| `breaker_open` | The model failed repeatedly | The same, at once |
| `timeout`, `rate_limited`, `provider_error` | The provider is slow or down, also after retries | The same, after at most `ANSWER_TIMEOUT_SECONDS` |
| `rejected` | Wrong key, model, or parameter | The same. Someone has to fix the settings: the log names the status |
| `stream_cut` | The connection broke during the reply | The unfinished text is replaced by the search results |
| `refused`, `truncated`, `invalid_output` | The model declined, ran out of tokens, or twice returned something that does not fit | Search results |
| `budget_exhausted` | Today's answers or money are used up | Search results, and when written answers return |
| `budget_unknown` | The database did not answer | Search results, if search still works |

The website's contract has fewer reasons: the budget is `daily_limit`, and all others are
`model_unavailable`.

## Prompts

A prompt is a file, `llm/prompts/NAME.vN.md`. Its version id is the number and a hash of the
text, such as `1-4be1c02a`, and is on every span. A drop in quality then leads to the change
that caused it. For a new wording add a file with the next number; the old one stays for
comparison. The hash shows an edit that forgot this.

## Telemetry

Names follow OpenTelemetry's
[GenAI conventions](https://github.com/open-telemetry/semantic-conventions-genai) v0.1.0,
which are still marked as in development and moved to that repository in 2026.

- **Span** `chat MODEL`: tokens (cached, reasoning), finish reason, time to the first
  text, prompt name and version, and our own `travelamulet.model.cost_usd`,
  `travelamulet.model.attempts`, and `travelamulet.outcome`.
- **Metrics:** `gen_ai.client.inference.duration`, `.time_to_first_chunk`,
  `.usage.input_tokens`, `.usage.output_tokens`, `travelamulet.model.cost`,
  `travelamulet.model.structured_outputs`, and `travelamulet.model.breaker.state`
  (0 closed, 1 half-open, 2 open).
- **Labels:** provider, model, operation, and outcome. Never an id or a text: each new
  value of a label is a new time series.

A call whose stream was cut has no token counts, because the provider reports them last. Its
worst case is in the daily limit and not in the cost metric.

## Settings

| Variable | Default | Meaning |
| --- | --- | --- |
| `ANSWER_MODEL_PROVIDER` | `none` | `none`, `local`, or `openai` |
| `ANSWER_MODEL` | empty | The model's name. Required unless the provider is `none` |
| `ANSWER_MODEL_LOCAL_URL` | `http://localhost:11434/v1` | Address of the `local` provider |
| `OPENAI_API_KEY` | empty | A secret. Required for `openai`; never sent to `local` |
| `ANSWER_REASONING_EFFORT` | empty | Such as `none` or `low`. Empty leaves it to the provider. Models accept different values |
| `ANSWER_MAX_OUTPUT_TOKENS` | `2000` | For one reply, hidden reasoning included |
| `ANSWER_TIMEOUT_SECONDS` | `45` | For one call with its retries and repair |
| `ANSWER_MAX_RETRIES` | `2` | |
| `ANSWER_BREAKER_FAILURES`, `ANSWER_BREAKER_OPEN_SECONDS` | `5`, `30` | |
| `ANSWER_PRICE_INPUT`, `ANSWER_PRICE_OUTPUT` | `0` | US dollars per million tokens. Required for `openai`. `local` always costs 0 |
| `ANSWER_PRICE_CACHED_INPUT` | the input price | |
| `ANSWER_PRICE_CACHE_WRITE` | 1.25 times the input price | OpenAI charges this since GPT-5.6 |
| `ANSWER_DAILY_LIMIT` | `200` | Answers a day |
| `ANSWER_DAILY_COST_USD` | `1` | Dollars a day |
| `ANSWER_DEBUG_LOG_CONTENT` | `false` | Log prompts and replies. Refused when `APP_ENV` is `production` |
| `DATABASE_URL` | empty | Holds the daily counters. Required for `openai`; without it `local` has no limits |

## Development With A Local Model

```bash
brew install ollama
OLLAMA_CONTEXT_LENGTH=16384 ollama serve      # in its own terminal; Ctrl-C stops it
ollama pull qwen3.5:4b

cd ai
export ANSWER_MODEL_PROVIDER=local ANSWER_MODEL=qwen3.5:4b ANSWER_REASONING_EFFORT=none
export DATABASE_URL=postgres://...            # with places loaded, for the tools check
uv run python -m travelamulet_ai.llm.check    # text, structured output, a tool round trip
```

**Set the context length.** Ollama gave the model 4,096 tokens by default on the development
Mac, too few for a handful of passages.

**Why `qwen3.5:4b`** (4.0 GB on disk, 4.2 GB in memory), chosen on 23 December 2026 from
Ollama's library: Qwen 4 and Mistral 5 start at 36 GB, and MiMo 2.6 and Ornith 1.5 at
6.6 GB, over our limit of 5 GB. It was compared with the newer `bonsai-2:9b` (3.2 GB). Both
filled every field right in five questions and made every tool call right in four. Qwen was
faster in most runs. Other small models, such as Gemma 4 and Ministral 3, were not tried.

| Measured on an Apple M3 Pro with 18 GB | |
| --- | --- |
| Writing, Mac shared with other work | 21 to 31 tokens per second |
| Writing, Mac under heavy load | 8 tokens per second |
| Reading, under heavy load | about 320 tokens per second |

Its numbers say nothing about the quality of the launched product. [Choosing the model](launch-model-choice.md) is about that one. It is there to build and
test the code without a key.

### A Real Session

23 December 2026, `qwen3.5:4b`, the Mac under heavy load, with the climate tool reading
stored Open-Meteo data:

```text
== text
Kalymnos offers cool limestone walls just above the sea with October's average of 24°C days
and 18°C nights despite 5 wet days, making it ideal for climbers who prefer moderate weather
over harsh extremes.
first text after 1.51 s
stop, 6.59 s, 155 tokens in, 46 out

== structured
TripWish(month=2, budget_usd=1500, travels_alone=True,
         wishes=['somewhere warm', 'good climbing', 'safe to go alone'])
repaired: False, 9.85 s, 354 tokens in, 66 out

== tools
tool_calls, 8.65 s, 675 tokens in, 47 out
  get_climate({"place_id":"wv-16754","month":10}) -> {"status": "ok", "place": "Kalymnos", ...
   "months": [{"month": 10, "high_c": 22.2, "low_c": 17.9, "high_f": 72, "low_f": 64, "wet_days": 3}]}
In October, Kalymnos has a daytime high of 22.2°C (72°F) and a nighttime low of 17.9°C (64°F).
There are typically about 3 wet days during this month, according to data from 2021-2025.
stop, 8.67 s, 826 tokens in (671 cached), 65 out
```

With an id that does not exist, the tool answered `unknown_place`, and the model wrote that the
climate "is unavailable as it is an unknown place" instead of inventing one.

## When I Would Not Build This

- **For an internal tool or a prototype,** the SDK with its own retries and a monthly limit
  at the provider is enough. This layer pays off because the page is public, someone pays for
  each answer, and there is a useful fallback without a model.
- **With several teams or providers,** I would run an existing gateway such as LiteLLM. It
  brings budgets and routing, and costs one more service to run. Here it would use more
  memory than the service it serves.
- **The breaker** is worth it only with a fallback. Without one, it turns slow errors into
  fast errors.
- **Taking the worst case first** is wrong for a busy service near its limit: calls that are
  running block others that would fit. At 200 answers a day that does not matter.
- **A counter in PostgreSQL** costs a write for every call. At hundreds of calls a second I
  would count in Redis and accept a small overrun.
