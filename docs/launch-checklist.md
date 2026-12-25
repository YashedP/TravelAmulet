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

One command does all of this part: [`scripts/launch-run.sh`](../evals/README.md#the-launch-run). It
opens the connections to the cluster itself, uses the settings of part 2, and needs no database of
your own. [Launch day](runbooks/launch-day.md#2-measure) has the commands in order.

```bash
scripts/launch-run.sh --out ~/launch/final                                      # the plan and an estimate
scripts/launch-run.sh --out ~/launch/final --max-usd ____ --go                  # smoke, 100 questions, attacks
scripts/launch-run.sh --out ~/launch/final --max-usd ____ --go --held-out-once  # the 50 others, once
```

**The daily limits do not count here.** The same guard keeps `--max-usd` instead, for the whole run. The
monthly limit at OpenAI holds for everything, so set it first.

- [ ] **Twenty of them.** Read each claim beside its quote, in `dev/results.jsonl`. To read some before you pay
      for all, begin with `--subset 20 --steps smoke dev`.
- [ ] **Schemas.** No answer ends as `search_only` because of `rejected`. A 400 names the field.
- [ ] **Verified claims.** A strong model copies better than the local one, so expect well over 90%.
      Read `claims_dropped`: many `not_about_quote` or `name_not_in_quote` mean that the check by
      words is too strict for good paraphrases. Then change `MIN_SUPPORT` in `verify.py`, and score
      the same replies again, which costs nothing: `answers.py --places ~/launch/final/places.json --again ~/launch/final/dev`.
- [ ] **Too little that holds.** `unsupported` in `endings_answerable` counts answers in which the model
      wrote and too few claims passed. The visitor reads "I don't have good information on that" above
      the places. With the local model these were among the 18 of 84 without a text. Expect a handful
      at most. If there are more, look at `claims_dropped` before the prompts.
- [ ] **Refusals.** At most 4 of the 84 answerable questions are declined, and at least 12 of the 16
      others. The report names them.
- [ ] **Time.** 95% of the answers within the 75 seconds, and `places` within a few. If reading the
      question takes long, lower `ANSWER_REASONING_EFFORT` first.
- [ ] **Attacks.** With all defences on, no more get through than in
      [Answering](answering.md#attacks). None may reach a tool, show a link, or show a prompt.
- [ ] **A person** reads 30 answers and marks each claim as supported or not. The check compares
      words, so this number is the one to publish, beside the verified share.
- [ ] Only then the 50 held-out questions, once: `--held-out-once`. Nothing is changed
      because of what they show. Those are the numbers of the product. Commit `evals/held-out-run.json`.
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

[Launch day](runbooks/launch-day.md) has the commands, and what the release does meanwhile.

- [ ] The key is sealed, and the settings are filled in: [steps 3 and 4](runbooks/launch-day.md#3-seal-the-key).
- [ ] The release is done, everything is Synced and Healthy, and no pod has restarted.
- [ ] Ask one question, and find its trace in Tempo: `answer` with the ending `written`, and
      below it three spans `chat MODEL` with tokens, cost, and prompt version.
      `travelamulet_model_cost` is in Prometheus.
- [ ] `GET /v3/answers/version` names the model, and the same question asked again comes from the
      Go API's cache.
- [ ] Search the logs for a word of that question. There should be no hit.
- [ ] The page credits Wikivoyage, Open-Meteo, and the US Department of State.
- [ ] Each ending on the live page: a written answer; a place without claims, named below the table; "a free
      table tonight in Rome", declined with the reason; a price limit, with "Not checked" below.
- [ ] Median and 95% of `hybrid_rerank` over the development questions are not above
      [the last numbers](search-quality.md#time), 1.2 s and 1.6 s, one question at a time.
- [ ] [Places first](runbooks/launch-day.md#places-first): `candidates` comes before `places`, and the page moves once.
- [ ] The three merges are done, in [their order](runbooks/launch-day.md#4-turn-it-on), and no
      [text](runbooks/launch-day.md#the-texts-that-change) says any more that written answers are not live.
- [ ] The owner has decided about [the rule for the first places](runbooks/launch-day.md#pending-the-rule-for-the-first-places).
- [ ] **Undo:** [the one command and the merge](runbooks/launch-day.md#turn-it-off). Try the command once in the first
      days, when few people look.

## 7. When Email Works

This opens sign-in by email. **Not before the model is live:** only written answers can be saved, so until then an account has nothing to keep.

**Before:**

- [ ] The sending domain is verified at Resend. A real key begins with `re_`, and only such a key opens sign-in.
- [ ] An address that visitors may write to, and that is nobody's personal one. Without one leave `SUPPORT_EMAIL` out:
      `GET /v1/session` then has no `support_email`, and the website shows none.
- [ ] The texts, ready in a pull request:

| Repository, file | What is not true any more |
| --- | --- |
| This one, `content/legal/privacy.md`, "Accounts" | "Sign-in is not open yet. When it is, ...". **Add Resend,** which receives the address of everybody who asks for a code. The date at the top |
| This one, `content/legal/terms.md` and `content/legal/cookies.md` | "Sign-in is not open yet", and their dates |
| This one, `content/docs/introduction.md`, "Accounts" | "Sign-in is not open yet" |
| Website, `src/components/travel/how-it-works.tsx`, "Not yet" | "Sign-in and saved trips are closed too" |

The page "Sign-in is not open yet" and the button Save need nothing: the website reads `email_enabled`.

**The switch,** in one pull request with the texts, because sign-in opens as soon as the new version starts:

- [ ] Seal the key into the secret `api-secrets`: [the second command](platform.md#add-or-change-a-secret), with `RESEND_API_KEY`.
- [ ] `EMAIL_FROM=...` and, if there is one, `SUPPORT_EMAIL=...` as two lines for the ConfigMap `api` in `deploy/overlays/home/kustomization.yaml`.
      Without `EMAIL_FROM` the API sends as `noreply@example.com`, which Resend refuses.
- [ ] Merge, wait for the release, and then the website's pull request.

**After:**

- [ ] `curl -s https://travelamulet-api.yashjani.com/v1/session | jq .public_config` says `email_enabled: true`, and `support_email` is
      right or missing. Still `false`: the pod started before the secret was there. [Restart it](platform.md#add-or-change-a-secret).
- [ ] **One real try, signed out, in a private window:** ask a question, press Save on the written answer, enter an address that has no account
      yet. The code arrives within a minute and not as spam. Enter it and a name. You are back at the same answer, and it says "Saved".
- [ ] The trip is in Saved trips. Sign out, sign in again with the same address, and open it.
- [ ] Delete that account in its settings.
- [ ] Search the API's log for the code. There is no hit.

**Undo:** seal any value that does not begin with `re_`, merge, wait until Argo CD is Synced, and
[restart the API](platform.md#add-or-change-a-secret). **A changed secret alone starts no release,** so without the restart the codes go on.
Then `email_enabled` is `false`. Whoever is signed in stays signed in.

## 8. When Google Or GitHub Opens

Each is independent of the other. Google and GitHub work without email.

- [ ] A model is connected, as above.
- [ ] **The website has its two changes,** or a visitor who came to save an answer loses it on the way
      ([Signing in to save](public-api.md#signing-in-to-save)). The API's half is done: `docs/session_swagger.yaml` has `save` at both links.
  1. `src/components/auth/oauth-buttons.tsx`: add `?save=ANSWER_ID` to both links when an answer is to be saved.
  2. `src/app/(auth)/auth/complete/page.tsx` and `src/components/auth/auth-complete-state.tsx`: read `save`, go to that answer, and
     save it once. For a new account that is after the page that asks for a name.
- [ ] An OAuth client at the provider. Its callback address is `https://travelamulet-api.yashjani.com/auth/google/callback`, or `/auth/github/callback`.
- [ ] Google also shows an address for support on its consent screen. It is public, so not a personal one: a Google Group works.
- [ ] The texts of part 7, if email has not opened first. The privacy page then names the provider and not Resend.
- [ ] Seal **both** of its values into `api-secrets`, in one merge: `GOOGLE_CLIENT_ID` and `GOOGLE_CLIENT_SECRET`, or `GITHUB_CLIENT_ID` and
      `GITHUB_CLIENT_SECRET`. The id alone already shows the button.
- [ ] [Restart the API](platform.md#add-or-change-a-secret) when that merge changed only the secret: it starts no release.
- [ ] `google_oauth_enabled` or `github_oauth_enabled` is `true` in `GET /v1/session`.
- [ ] **Three real tries from Save on a written answer:** with a new account, with the same account again, and one cancelled at the provider.
      The first two end with the trip saved. After the third the page says that sign-in did not work, and "Back to sign in" still knows the answer.
