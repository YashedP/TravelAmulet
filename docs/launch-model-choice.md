---
title: "Choosing the model"
description: "What the AI service needs from an OpenAI model, and how to compare two for a few cents"
order: 35
---

# Choosing The Model

No name and no price stands here on purpose: both change every few months, and a guess would cost money.
Read them on the day.

- [OpenAI's models](https://developers.openai.com/api/docs/models), and the page of each candidate
- [OpenAI's prices](https://developers.openai.com/api/docs/pricing), standard tier

| To fill in | Candidate A | Candidate B |
| --- | --- | --- |
| Name for the API (`ANSWER_MODEL`) | ____ | ____ |
| Input, dollars for a million tokens | ____ | ____ |
| Cached input | ____ | ____ |
| Cache write | ____ | ____ |
| Output | ____ | ____ |
| Accepted `reasoning.effort` values, and the lowest | ____ | ____ |
| Requests and tokens a minute for your account | ____ | ____ |

## What The Service Needs

| Need | Why | Look for on the model's page |
| --- | --- | --- |
| **Responses API with streaming** | The only API the code speaks (`llm/responses.py`), and every call is streamed | "Responses" and "Streaming" |
| **Structured output with strict schemas** | All three calls of an answer fill a form. Without it no answer is written | "Structured outputs". A fine-tuned model refuses lengths and ranges, which our schemas have |
| **About 32,000 tokens of context** | The largest call reads up to 25 passages. A passage has about 2,200 characters at most, so that is about 14,000 tokens, and the reply comes on top | Any current model has more |
| **A reasoning effort that is low or none** | Hidden reasoning is paid as output, counts against `ANSWER_MAX_OUTPUT_TOKENS`, and makes the visitor wait | Models accept different values, and some refuse `none` |
| **Function calling** | Only `llm.check` uses it. The steps of an answer give the model no tools | Nice to have |

Not needed: images, audio, hosted tools, storage of replies (`store` is off), or a conversation state.

## Speed, And The 3 Seconds

The [target](reliability.md#written-answers-and-the-3-seconds) says that the first places come within 3 seconds. **One of the three calls runs
before the first places, and two before the choice:**

```text
read (call 1) -> search, 1.4 s -> check -> CANDIDATES -> select (call 2) -> gather, 0.2 s -> PLACES -> write (call 3)
```

Search and check take about 1.6 seconds, so **the first call has about 1.4 seconds**. It is short: about 1,500 tokens in and 200 out. A model
that thinks first may not make it. The second call, 3,300 in and 100 out, decides how long the visitor reads places that nobody has judged. The third is
the long one, and the visitor reads the choice meanwhile.

So look at "Seconds for `read`" first, and then at "for `select`". **The report's "Places within 3 seconds" means the choice** and not the
first places. The run does not ask for candidates, but they are sent as soon as `check` is done, and the time of each step is kept:

```bash
jq -s '[.[].steps | select(.select) | .read + .search + .check] | (map(select(. <= 3)) | length) / length' ~/launch/a/dev/results.jsonl
```

When every candidate model misses the target, that is a decision and not a bug: a faster model, a lower effort, or a later target.

## Comparing Two Models

The same 20 questions, of every kind, for each model. Each has its own folder.

```bash
export ANSWER_MODEL_PROVIDER=openai
read -rs OPENAI_API_KEY && export OPENAI_API_KEY

export ANSWER_MODEL=____ ANSWER_REASONING_EFFORT=____
export ANSWER_PRICE_INPUT=____ ANSWER_PRICE_CACHED_INPUT=____ ANSWER_PRICE_OUTPUT=____
scripts/launch-run.sh --out ~/launch/a --subset 20 --steps smoke dev                       # the estimate
scripts/launch-run.sh --out ~/launch/a --subset 20 --steps smoke dev --max-usd 0.50 --go

# The settings of the other model, and then the same with ~/launch/b
scripts/launch-run.sh --compare ~/launch/a ~/launch/b
```

**What it costs.** For 20 questions about 137,000 tokens are read and 11,000 written, by the count of the local model:
`0.137 x input price + 0.011 x output price` dollars. With reasoning, up to 20 x 3 x `ANSWER_MAX_OUTPUT_TOKENS`
are written. That is rough. The smoke test measures one real answer, and the run stops there when the rest
would not fit into `--max-usd`.

**How to decide.** With 20 questions one question is 5 points, so only large differences mean something.

1. Any "Model calls without a reply": not this one, or not with this effort.
2. Claims that passed the check: well over 90%.
3. "Of those to decline, declined", and nothing in "Wrongly declined".
4. Seconds to the places.
5. Dollars for an answer. Times 200 answers a day, is that within `ANSWER_DAILY_COST_USD`?

Take the cheaper one when both are good. Then read ten of its answers yourself, in `results.jsonl` in `dev/`. The full run
can go on in the same folder: it asks only what is missing.

## The Settings

On your machine they are exported as above. For the site they are in
[`deploy/overlays/home/written-answers`](../deploy/overlays/home/written-answers/kustomization.yaml).

| Setting | How to choose it |
| --- | --- |
| `ANSWER_MODEL` | The name for the API. A name with a date does not change under you |
| `ANSWER_REASONING_EFFORT` | The lowest that the model accepts. Raise it only if the numbers get better |
| `ANSWER_PRICE_INPUT`, `_CACHED_INPUT`, `_CACHE_WRITE`, `_OUTPUT` | From the price list. A wrong price makes the daily limit wrong |
| `ANSWER_MAX_OUTPUT_TOKENS` | `2000` is enough without reasoning. With it, start higher: OpenAI suggests 25,000 while you try. It also raises the worst case that is set aside before each call |
| `ANSWER_TIMEOUT_SECONDS` | Above the slowest call of the run, and below 75, which the three calls share |
| `ANSWER_DAILY_LIMIT`, `ANSWER_DAILY_COST_USD` | [The runbook](runbooks/launch-day.md#the-limits) |
