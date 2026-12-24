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

One pull request, with four changes:

1. `deploy/overlays/home/written-answers/kustomization.yaml`: the model, the effort, the prices, and the
   [limits](#the-limits).
2. `deploy/overlays/home/kustomization.yaml`: add `- openai.sealed.yaml` to `resources`, and remove the `#` in
   front of `components: [written-answers]`.
3. `evals/held-out-run.json`, if the held-out questions were asked.
4. The texts that say written answers are not live: `content/legal/privacy.md` (OpenAI then receives the questions, so it
   has to say so from the first one on), `content/docs/introduction.md`, and both READMEs. On the website, `writtenAnswers`
   in `src/config/site.ts`, as its own pull request at the same time.

`make deploy-check`, then merge. After about seven minutes the files are in the cluster, and the
[release](../releases.md) begins.

### What The Release Does

| Minute | What happens |
| --- | --- |
| 0 | A second AI service starts, with the model. A missing name or price stops it here, and the old one stays |
| 0.5 | A tenth of the questions go to it. **These visitors get written answers, and the others search results** |
| 4 | Half of them |
| About 7 | All of them |

- **It is judged by what it can be compared in:** errors, climates and advisories, and the time to the places *of
  answers without a text*. A written answer shows its places only after two calls of the model, so it is slower by design.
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

- [ ] **Ask one question** on the site as soon as the release is done. The places appear, and a text with sources follows.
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
- [ ] **`TravelAmuletErrorBudgetBurn` with `slo=answers` may speak.** It counts every answer whose places took over 3
      seconds, written ones too. If the report says that most do, it is expected, and the
      [target](../reliability.md#written-answers-and-the-3-seconds) needs a decision.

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

**For good:** put the `#` back in front of `components: [written-answers]`, and merge. After about 15 minutes no version has a
model, and cached answers are no longer shown. The sealed key can stay for the next time.

**If the key leaked:** revoke it in OpenAI's console first. The site then shows search results by itself.
