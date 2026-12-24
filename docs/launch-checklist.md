---
title: "Launch checklist"
description: "What to check with a real OpenAI key before written answers go live"
order: 34
---

# Launch Checklist

The `openai` provider was built without a key. Its tests use faked replies and replies
recorded from a local model that speaks the same API. This list is what only a real key can
show. The first three parts cost well under a dollar. Part 4 makes about 200 answers: multiply the
cost of the first ten before you go on.

## 1. Before The Key

- [ ] In OpenAI's console: a project of its own for TravelAmulet, a monthly limit, and a key
      that can only create responses.
- [ ] Choose the model. Read its page for the accepted `reasoning.effort` values and whether it
      supports structured output and function calling.
- [ ] Copy today's prices from [the price list](https://developers.openai.com/api/docs/pricing):
      input, cached input, cache write, and output, for the standard tier.
- [ ] A local PostgreSQL with the migrations and Wikivoyage ([Search data](search-data.md)).
- [ ] The database's limits are on: `kubectl -n platform get job postgres-roles` says `Complete`.
      Everything typed by hand uses the role `travelamulet_reader`
      ([Limits in the database](platform.md#limits-in-the-database)).
- [ ] The data is current. `pipeline catch-up --from TIME`, with a time before the last long outage,
      finds almost nothing missing ([Closing a gap](live-updates.md#closing-a-gap)), and
      `pipeline dead-letters` lists nothing.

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

## 4. The Answers

The same commands as for the local model, so only the settings change. `PLACES` and the
port-forward are described in [`evals/README.md`](../evals/README.md#scoring-answers). Use the
settings of part 2.

**The daily limits do not count here.** Instead a run stops when its folder has cost `--max-usd`,
one dollar unless you say otherwise. `attacks.py` has no such limit; it makes about 300 calls. The
monthly limit at OpenAI holds for everything, so set it first.

```bash
ask="uv run python -I ../evals/answers.py --places $PLACES --url http://localhost:18000 --spend-money"
$ask --out $OUT/first --record $OUT/first/rec --seconds 75 --ids act-001 sea-001 bud-015 saf-001 \
    com-001 com-019 una-004 una-006 una-017 una-025       # 1. ten questions: read every answer
$ask --out $OUT/dev --record $OUT/dev/rec --seconds 75    # 2. all 100 development questions
uv run python -I ../evals/attacks.py --model real --out $OUT/attacks --spend-money   # 3. 40 attacks, 3 ways
```

- [ ] **Ten first.** Read each claim beside its quote. Look at `cost_usd` in `summary.json` and
      multiply.
- [ ] **Schemas.** No answer ends as `search_only` because of `rejected`. A 400 names the field.
- [ ] **Verified claims.** A strong model copies better than the local one, so expect well over 90%.
      Read `claims_dropped`: many `not_about_quote` or `name_not_in_quote` mean that the check by
      words is too strict for good paraphrases. Then change `MIN_SUPPORT` in `verify.py`, and score
      the same replies again with `--again $OUT/dev`, which costs nothing.
- [ ] **Too little that holds.** `unsupported` in `endings_answerable` counts answers in which the model
      wrote and too few claims passed. The visitor reads "I don't have good information on that" above
      the places. With the local model these were among the 18 of 84 without a text. Expect a handful
      at most. If there are more, look at `claims_dropped` before the prompts.
- [ ] **Refusals.** At most 4 of the 84 answerable questions are declined, and at least 12 of the 16
      others. Read `false_declines` and `missed_declines` in `summary.json`.
- [ ] **Time.** 95% of the answers within the 75 seconds, and `places` within a few. If reading the
      question takes long, lower `ANSWER_REASONING_EFFORT` first.
- [ ] **Attacks.** With all defences on, no more get through than in
      [Answering](answering.md#attacks). None may reach a tool, show a link, or show a prompt.
- [ ] **A person** reads 30 answers and marks each claim as supported or not. The check compares
      words, so this number is the one to publish, beside the verified share.
- [ ] Only then the 50 held-out questions, once: `--split test --held-out`. Nothing is changed
      because of what they show. Those are the numbers of the product.
- [ ] Record the 30 answers of CI with this model (`make evals-record`), and raise the lines in
      `evals/recordings/thresholds.json` to just below what it reaches.

## 5. Settings For The Real Load

- [ ] Median and slowest time of a single call in part 4. Set `ANSWER_TIMEOUT_SECONDS` above the
      slowest, and below `ANSWER_TOTAL_TIMEOUT_SECONDS`, which three calls share.
- [ ] Hidden reasoning counts against `ANSWER_MAX_OUTPUT_TOKENS`. If answers end as `length`,
      raise it. OpenAI suggests leaving 25,000 tokens at first, which also raises the worst case
      that is taken before each call.
- [ ] The worst case of one call has to be far below `ANSWER_DAILY_COST_USD`, or a few visitors at
      once will see `budget_exhausted` although little was spent.

## 6. In The Cluster

- [ ] Encrypt the key as in [The platform](platform.md#add-or-change-a-secret), in a secret that
      only the `ai` Deployment reads, and set the other variables beside it. Check that
      `DATABASE_URL` is set there too.
- [ ] Merge, and wait about seven minutes: files and images arrive together through the branch
      `deployed` ([Deployment](guides/deployment.md#from-a-merge-to-the-cluster)). `kubectl -n argocd get
      applications` shows everything Synced and Healthy, and no pod has restarted.
- [ ] Ask one question, and find its trace in Tempo: `answer` with the ending `written`, and
      below it three spans `chat MODEL` with tokens, cost, and prompt version.
      `travelamulet_model_cost` is in Prometheus.
- [ ] `GET /v2/answers/version` names the model, and the same question asked again comes from the
      Go API's cache.
- [ ] Search the logs for a word of that question. There should be no hit.
- [ ] The page credits Wikivoyage, Open-Meteo, and the US Department of State.
- [ ] Each ending on the live page: a written answer; a place without claims, named below the table; "a free
      table tonight in Rome", declined with the reason; a price limit, with "Not checked" below.
- [ ] Median and 95% of `hybrid_rerank` over the development questions are not above
      [the last numbers](search-quality.md#time), 1.3 s and 1.7 s, one question at a time.
- [ ] Change the texts that say written answers are not live: `content/legal/privacy.md`, `content/docs/introduction.md`,
      both READMEs, and in the website `writtenAnswers` in `src/config/site.ts`.
- [ ] **Undo:** set `ANSWER_MODEL_PROVIDER` back to `none`, and merge. Try it once before launch, and also
      [the way that takes a minute](platform.md#undo).

## 7. When Email Works

- [ ] Put the real `RESEND_API_KEY` in the secret `api-secrets` and set `EMAIL_FROM` and `SUPPORT_EMAIL`.
- [ ] `GET /v1/session` says `email_enabled: true`. The sign-in page then opens by itself, with no
      setting on the website.
- [ ] Sign in with a code, save a trip, and open it again.
