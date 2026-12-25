---
title: "Launch day"
description: "Turn written answers on, watch them, and turn them off"
order: 26
---

# Launch Day

From a key to written answers on the site. Everything is prepared, and nothing here needs new code.
[The checklist](../launch-checklist.md) says what each number should be.

**Stop at once:** [Turn it off](#turn-it-off).

## 1. Before The Key

- In OpenAI's console: a project of its own, a monthly limit, and a key that can only create responses.
- [Choose the model](../launch-model-choice.md), and fill in its names and prices.
- `export KUBECONFIG=~/.kube/travelamulet.yaml`, and check that nothing is being released:

  ```bash
  kubectl -n travelamulet get rollouts        # CURRENT, UP-TO-DATE and AVAILABLE are 1
  kubectl -n argocd get applications          # all Synced and Healthy
  ```

- One free rehearsal, to see what a report looks like: `scripts/launch-run.sh --out ~/launch/rehearsal --offline --go --max-usd 2`

## 2. Measure

In one terminal, so that the key is in this shell and in no file:

```bash
read -rs OPENAI_API_KEY && export OPENAI_API_KEY      # paste, Enter. Nothing is shown
export ANSWER_MODEL_PROVIDER=openai ANSWER_MODEL=____ ANSWER_REASONING_EFFORT=____
export ANSWER_PRICE_INPUT=____ ANSWER_PRICE_CACHED_INPUT=____ ANSWER_PRICE_OUTPUT=____
scripts/launch-run.sh --out ~/launch/final                        # says what would run. Costs nothing
scripts/launch-run.sh --out ~/launch/final --max-usd ____ --go    # smoke test, 100 questions, attacks
```

- **What it costs, roughly:** `1.7 x input price + 0.15 x output price` dollars, and with the held-out questions
  `2.1 x input + 0.18 x output`. The prices are for a million tokens. The counts come from a small local model that does
  not reason; one that does writes several times as much. Give about twice the estimate as `--max-usd`.
- **It stops by itself** after one call when the key, the model, or a setting is refused, after the smoke test when
  the rest would not fit into `--max-usd`, after three failures of the provider in a row, and at the limit.
- **Stopped, it goes on** with the same command. Nothing is paid twice.
- **Read the report,** `~/launch/final/report-openai-MODEL.md`, beside [the checklist](../launch-checklist.md#4-the-answers).
  Read 20 answers. Change what has to be changed now, and measure again in a new folder.

When you will change nothing more, the held-out questions. **This works once, for good:**

```bash
scripts/launch-run.sh --out ~/launch/final --max-usd ____ --go --held-out-once
git add evals/held-out-run.json                                   # and commit it
```

## 3. Seal The Key

```bash
printf %s "$OPENAI_API_KEY" | kubectl create secret generic openai --namespace travelamulet \
  --dry-run=client -o yaml --from-file=OPENAI_API_KEY=/dev/stdin \
  | kubeseal --controller-namespace kube-system --format yaml \
  > deploy/overlays/home/openai.sealed.yaml
grep -c encryptedData deploy/overlays/home/openai.sealed.yaml     # 1
unset OPENAI_API_KEY
```

The file is safe in Git: only the cluster can open it. The key itself is never printed.

## 4. Turn It On

**Three merges, in this order.** The website is another repository,
[TravelAmulet-Frontend](https://github.com/YashedP/TravelAmulet-Frontend). Prepare all three pull requests before the
first merge, each with a green CI. [The texts](#the-texts-that-change) are listed below.

| | Repository | What | Merge it when |
| --- | --- | --- | --- |
| 1 | This one | The privacy page alone. It names the day on which OpenAI starts to receive questions | First. Wait until `/legal/privacy` on the site shows it: a release, and up to 5 minutes in the website's cache |
| 2 | This one | The model | 1 is on the site, and no release is running |
| 3 | Website | `writtenAnswers: true` in `src/config/site.ts`, and its texts | 2 is `Healthy`, and you have seen one written answer. Then at once |

- **Why the privacy page goes alone:** the API serves it. In one merge with the model, some visitors would still read
  "No language model is connected today" while OpenAI already has their question.
- **Why the website goes last:** its texts say that written answers are live, and a release of the model can be taken back.
- **What a visitor sees between 2 and 3:** a written answer starts in the shape of the search list and moves once, by
  about 180 pixels. The home page still says "not switched on yet". Neither breaks anything, so there is no hurry within the
  hour, but **do not leave it for another day.** The other way round every answer would move, because all of them are search results.

The second pull request:

1. `deploy/overlays/home/written-answers/kustomization.yaml`: the model, the effort, the prices, and the
   [limits](#the-limits).
2. `deploy/overlays/home/kustomization.yaml`: add `- openai.sealed.yaml` to `resources`, and remove the `#` in
   front of `components: [written-answers]`.
3. `evals/held-out-run.json`, if the held-out questions were asked.
4. This repository's other texts.

`make deploy-check`, then merge. After about seven minutes the files are in the cluster, and the
[release](../releases.md) begins.

### The Texts That Change

Search for the words, because line numbers move.

| Repository, file | What is not true any more |
| --- | --- |
| This one, `content/legal/privacy.md` | "The language model": "No language model is connected today", "Written answers are planned", "This page will change". In "Your IP address": "Once there are written answers". The date at the top |
| This one, `content/docs/introduction.md` | "This is search, not advice", and "Written answers ... are built but not switched on" |
| This one, `README.md` | "Today every answer is search only", "at launch" in the drawing, "without a language model unless it says so" above the numbers, and "Written answers in production" in the list of what is missing |
| This one, `ai/README.md`, `docs/runbooks/budget-nearly-used.md` | "which is how it runs until launch", "no model is connected yet" |
| This one, `docs/model-interface.md`, `docs/answering.md` | "what is deployed until launch", "Search only, which is live" |
| Website, `src/config/site.ts` | `writtenAnswers: false`. **It also removes** the home page's "Written answers are not switched on yet", in `src/components/travel/home.tsx` |
| Website, `src/components/travel/how-it-works.tsx`, the steps | "Once a model is connected, three more steps follow": the steps 5 to 7 are live. "You get today's page" |
| The same file, "Live today" and "Not yet" | Written answers move to the left. Sign-in and saved trips stay on the right until [sign-in opens](../launch-checklist.md#7-when-email-works) |
| The same file, "Why every claim has a source" | "Today" and "With a model" |
| The same file, **its numbers** | "9 of 16" and "none of the 84": rows "Declined" of the launch report. "36" and "5" of 40 attacks came from a scripted model: add those of the real one. The table "How well it works, measured" and its "without a language model": keep those rows, say that they are for search, and add the held-out numbers, [the claims that a person checked](../launch-checklist.md#4-the-answers), and the time to the first places |
| Website, `README.md`, `docs/api-needs.md` | "Today every answer is search only", "Every answer is search only until a model is connected" |
| Website, `e2e/content-pages.e2e.ts` | The test that looks for "Written answers are not switched on" |

Sentences about sign-in change on [another day](../launch-checklist.md#7-when-email-works).

### What The Release Does

| Minute | What happens |
| --- | --- |
| 0 | A second AI service starts, with the model. A missing name or price stops it here, and the old one stays |
| 0.5 | A tenth of the questions go to it. **These visitors get written answers, and the others search results** |
| 4 | Half of them |
| About 7 | All of them |

- **It is judged by what it can be compared in:** errors, climates and advisories, and the time to the places *of
  answers without a text*. A written answer sends `places` only after two calls of the model, so it is slower by design.
  Until 24 December 2026 that would have counted as a slow version: with 12 written answers among 47,
  the old rule took the version back, and the new one does not ([how it was tried](../releases.md#when-the-model-is-turned-on)).
- **The checks ask for no text,** so a release costs nothing. It also means that **nothing in the release looks at a written
  answer.** A version with a key that OpenAI refuses is promoted, because visitors still get search results.
  That is what the first hour is for.
- **In these seven minutes** the same question can come back with or without a text. That is no fault.

```bash
kubectl -n travelamulet get rollout ai -w
```

`Degraded`: [a release was taken back](release-stopped.md).

## 5. The First Hour

- [ ] **Ask one question** on the site as soon as the release is done. Places appear, and a text with sources follows.
      Then merge the website's pull request.
- [ ] **Places first, then the choice:** [the check below](#places-first).
- [ ] **The model is the right one:** `kubectl -n travelamulet port-forward svc/ai 18000:8000`, and in another terminal
      `curl -s localhost:18000/v3/answers/version` names it.
- [ ] **Its trace,** in Grafana, Explore, Tempo: `{resource.service.name="travelamulet-ai" && name="answer" && span.travelamulet.ending="written"}`.
      Below it are three spans `chat MODEL`, with tokens and `travelamulet.model.cost_usd`.
- [ ] **Failures:** `{resource.service.name="travelamulet-ai" && name=~"chat .*" && status=error}` is empty. The attribute
      `error.type` says why: `rejected` is the key, the model, or a setting.
- [ ] **Dashboard TravelAmulet,** row "The language model": calls by outcome are `ok`, the circuit breaker is at 0, and the
      cost grows by about what the report said for an answer.
- [ ] **Row "Answers":** by how they ended, `written` appears. "Why answers were declined or fell back" shows no
      `model_unavailable`.
- [ ] **OpenAI's usage page** agrees with the dashboard's cost.
- [ ] **Ask the same question again:** it comes at once, from the cache.
- [ ] **Each ending once:** "a free table tonight in Rome" is declined with a reason. A question with a price limit has
      "Not checked".
- [ ] **Search the logs** for a word of your question. There is no hit.
- [ ] **After an hour:** the cost so far, times the hours left until midnight UTC, against `ANSWER_DAILY_COST_USD`.
- [ ] **`TravelAmuletErrorBudgetBurn` with `slo=answers` may speak.** Until [its rule is changed](#pending-the-rule-for-the-first-places)
      it does not see the candidates, and counts most written answers as late. Compare with the first places before you look for a fault.

### Places First

Version 3 of [the internal contract](../internal-api.md#candidates) goes live with the model, and no visitor has met it before. While the model still
chooses, the page shows what search found. Ask something new, because a cached answer has no `candidates`:

```bash
API=https://travelamulet-api.yashjani.com; JAR=$(mktemp)
TOKEN=$(curl -s -c $JAR $API/v1/session | jq -r .csrf_token)
curl -sN -b $JAR -H "X-CSRF-Token: $TOKEN" -H 'Content-Type: application/json' \
  -d '{"question":"Quiet islands in Greece for swimming in May"}' $API/v1/answers \
  | while IFS= read -r line; do case $line in event:*) echo "$(date +%T) $line";; esac; done
rm $JAR
```

| Stream | It means |
| --- | --- |
| `answer`, `candidates`, `places`, `lead`..., `claim`..., `done` | **Right.** `candidates` once, seconds before `places` |
| `answer`, `candidates`, `done` | Right too: the model found that none of them fits |
| `answer`, `done` | Right for "a free table tonight in Rome": declined before there were places to choose from |
| `answer`, `candidates`, `places`, `mode`, `done` | The model failed, and the visitor kept the search results. Once is no fault. Often: look at the failed calls |
| `answer`, `places`, `lead`... | Written, but without candidates. Look for `candidates not shown` in the API's log |
| `answer`, `places`, `done` | No model: `mode` in `answer` is `search_only` |

- [ ] **On the page, in a new question:** the candidates stand there with their quotes and no judgment, under "Found in the guide. Checking
      which of these fit your question." Then the places that were not chosen fade and are named below, the others take their order in
      **one** move, and the text fills in.
- [ ] **Once more, and scroll while it checks:** now no row moves by itself. The button "Show in order of fit" does it.
- [ ] **After a reload** the same places stand there at once, in the final order.
- [ ] **On the dashboard,** "Time until the first places" shows the *choice* until the rule below is applied. The first places are in Explore, Prometheus:

  ```promql
  # Half and 95% of the answers that were not cached had something to read after
  histogram_quantile(0.5,  sum by (le) (increase(travelamulet_answer_time_to_first_places_seconds_bucket{service_name="travelamulet-api"}[1h])))
  histogram_quantile(0.95, sum by (le) (increase(travelamulet_answer_time_to_first_places_seconds_bucket{service_name="travelamulet-api"}[1h])))
  # Since the API started: written answers that were not cached, and how many had candidates. The second is the same or a little higher
  sum(travelamulet_answers_total{service_name="travelamulet-api", mode="written", cache="miss", outcome="answered"})
  sum(travelamulet_answer_time_to_candidates_seconds_count{service_name="travelamulet-api"})
  ```

- [ ] **In a trace** of the span `answer`, the event `candidates sent` comes before `places sent`. When candidates are late too, the step `read`
      is slow: it is the only call of the model before them.

### Pending: The Rule For The First Places

**Not applied. It waits for the owner,** because this rule's alerts reach the owner's phone. Best before the launch: without a model
both rules give the same numbers, so nothing changes until then.

The target says "the first places came within 3 seconds". The rule reads `travelamulet_answer_time_to_places`, which is the time of the
event `places`. For a written answer that is the model's *choice*, and the candidates that the visitor has been reading since are not counted.
The API now also measures `travelamulet_answer_time_to_first_places`: one value for each answer that was not cached, at `candidates` or `places`, whichever comes first.

In the monitoring stack's repository, `prometheus/rules/travelamulet-slo.yml`, two records change. Only the metric's name is new:

```yaml
      - record: travelamulet:answers_with_places:count1m
        expr: |
          sum(
            (travelamulet_answer_time_to_first_places_seconds_count{service_name="travelamulet-api"}
              - last_over_time(travelamulet_answer_time_to_first_places_seconds_count{service_name="travelamulet-api"}[1h] offset 1m) >= 0)
            or travelamulet_answer_time_to_first_places_seconds_count{service_name="travelamulet-api"}
          ) or vector(0)
      - record: travelamulet:answers_in_time:count1m
        expr: |
          sum(
            (travelamulet_answer_time_to_first_places_seconds_bucket{service_name="travelamulet-api", le="3"}
              - last_over_time(travelamulet_answer_time_to_first_places_seconds_bucket{service_name="travelamulet-api", le="3"}[1h] offset 1m) >= 0)
            or travelamulet_answer_time_to_first_places_seconds_bucket{service_name="travelamulet-api", le="3"}
          ) or vector(0)
```

- **The same new name** in the input series of `prometheus/tests/travelamulet-slo_test.yml`, and in the dashboard's panels "Slowest 5% wait
  for places over" and "Time until the first places". A further panel "Time until the choice" can keep the old metric.
- **Before it is applied,** ask Prometheus for `travelamulet_answer_time_to_first_places_seconds_count`. It has to be there, or the target sees no answers but failed ones.
- **Nothing else changes:** the 3 seconds, the 95%, the burn rates, and failed answers, which still count as late.
- **The choice then has no target.** After a week, look at its time and decide whether it needs one.

## The Limits

| Limit | Now | Where | Over it |
| --- | --- | --- | --- |
| Money for everybody, each UTC day | $1 | `ANSWER_DAILY_COST_USD`, in `written-answers/kustomization.yaml` | Search results, and when written answers return |
| Written answers for everybody, each UTC day | 200 | `ANSWER_DAILY_LIMIT`, the same file | The same |
| Written answers for one visitor, each UTC day | 20 | `ASK_VISITOR_DAILY_WRITTEN_ANSWERS`, a line for the ConfigMap `api` in `deploy/overlays/home/kustomization.yaml` | Search results |
| Questions of one visitor | 10 at once, then one a minute | `ASK_RATE_LIMIT_REQUESTS`, `ASK_RATE_LIMIT_WINDOW`, the same place | "Too many questions" |
| Money in a month | yours | OpenAI's console | Search results |

Change the line and merge. It is a release like any other, about 15 minutes in all. What was counted today stays counted.
With another daily sum, also change the $0.80 in the rule `TravelAmuletBudgetNearlyUsed`, in the monitoring stack's repository.

## Turn It Off

**Now, in one step.** This says that today's money is spent. The next question already gets search results, in every
version that runs:

```bash
kubectl -n platform exec postgres-0 -- psql -U postgres -d travelamulet -c "
  INSERT INTO daily_usage (day, meter, amount)
  VALUES ((now() AT TIME ZONE 'utc')::date, 'model_cost_nano_usd', 1000000000000000)
  ON CONFLICT (day, meter) DO UPDATE SET amount = excluded.amount"
```

**It ends at midnight UTC.** An answer that is being written may still finish, and answers in the cache stay for a day.
To take it back today, set `amount` to what was spent, in billionths of a dollar.

**For good:** put the `#` back in front of `components: [written-answers]`, and merge. Then take the website's pull request and
[the texts](#the-texts-that-change) back too. After about 15 minutes no version has a
model, and cached answers are no longer shown. The sealed key can stay for the next time.

**If the key leaked:** revoke it in OpenAI's console first. The site then shows search results by itself.
