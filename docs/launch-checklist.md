---
title: "Launch checklist"
description: "What to check with a real OpenAI key before written answers go live"
order: 34
---

# Launch Checklist

The `openai` provider was built without a key. Its tests use faked replies and replies
recorded from a local model that speaks the same API. This list is what only a real key can
show. It costs well under a dollar.

## 1. Before The Key

- [ ] In OpenAI's console: a project of its own for TravelAmulet, a monthly limit, and a key
      that can only create responses.
- [ ] Choose the model. Read its page for the accepted `reasoning.effort` values and whether it
      supports structured output and function calling.
- [ ] Copy today's prices from [the price list](https://developers.openai.com/api/docs/pricing):
      input, cached input, cache write, and output, for the standard tier.
- [ ] A local PostgreSQL with the migrations and Wikivoyage ([Search data](search-data.md)).

## 2. On A Developer's Machine

```bash
cd ai
read -rs OPENAI_API_KEY && export OPENAI_API_KEY      # not in the shell history
export DATABASE_URL=postgres://...
export ANSWER_MODEL_PROVIDER=openai ANSWER_MODEL=MODEL ANSWER_REASONING_EFFORT=low
export ANSWER_PRICE_INPUT=... ANSWER_PRICE_CACHED_INPUT=... ANSWER_PRICE_OUTPUT=...
export ANSWER_DAILY_LIMIT=20 ANSWER_DAILY_COST_USD=0.50
uv run python -m travelamulet_ai.llm.check --spend-money
```

- [ ] `text`: the words appear one after another, not all at the end.
- [ ] `structured`: month 2, budget 1500, alone, and `repaired: False`. A 400 here means that the
      schema breaks a rule of strict output.
- [ ] `tools`: one call with the right id and month, then an answer with the tool's numbers. A 400
      in the second step means that the reasoning items did not go back as they came.
- [ ] Tokens and dollars are not zero. After a few minutes, compare them with OpenAI's usage page:
      they should agree to the cent. If not, look at cached and cache write tokens first.
- [ ] `counted today` shows the same dollars in billionths (`model_cost_nano_usd`), not the much
      larger worst case.
- [ ] Run it again within a minute: are cached tokens reported? Short prompts may never be cached.

## 3. Failures

Each one should print `FAILED` with the reason, and no key or prompt in the output.

- [ ] Wrong key (`OPENAI_API_KEY=wrong`): `rejected`, at once and without a retry.
- [ ] `ANSWER_MODEL=no-such-model`: `rejected`.
- [ ] `ANSWER_REASONING_EFFORT=nonsense`: `rejected`.
- [ ] `ANSWER_TIMEOUT_SECONDS=0.5`: `timeout`. `model_cost_nano_usd` rises by the worst case.
- [ ] `ANSWER_MAX_OUTPUT_TOKENS=16` with `structured`: `truncated`.
- [ ] `ANSWER_DAILY_COST_USD=0.00001`: `budget_exhausted`, and nothing on OpenAI's usage page.
- [ ] Network off: `provider_error` after three attempts.

A real rate limit, an outage, and a refusal cannot be ordered. Their handling is tested with
faked replies only.

## 4. Settings For The Real Load

- [ ] Median and slowest time of 20 answers. Set `ANSWER_TIMEOUT_SECONDS` above the slowest.
- [ ] Hidden reasoning counts against `ANSWER_MAX_OUTPUT_TOKENS`. If answers end as `length`,
      raise it. OpenAI suggests leaving 25,000 tokens at first, which also raises the worst case
      that is taken before each call.
- [ ] The worst case of one call has to be far below `ANSWER_DAILY_COST_USD`, or a few visitors at
      once will see `budget_exhausted` although little was spent.

## 5. In The Cluster

- [ ] Encrypt the key as in [The platform](platform.md#add-or-change-a-secret), in a secret that
      only the `ai` Deployment reads, and set the other variables beside it. Check that
      `DATABASE_URL` is set there too.
- [ ] Merge, ask one question, and find its span `chat MODEL` in Tempo with tokens, cost, and
      prompt version, and `travelamulet_model_cost` in Prometheus.
- [ ] Search the logs for a word of that question. There should be no hit.
- [ ] The page credits Wikivoyage and Open-Meteo.
- [ ] **Undo:** set `ANSWER_MODEL_PROVIDER` back to `none`, and merge. Try it once before launch.
