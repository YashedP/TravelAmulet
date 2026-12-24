# Evaluation questions

150 travel questions with places that English Wikivoyage supports as good
answers. They measure whether search puts a good place in the top 10, and later
whether written answers are backed by their sources.

> ## The test split is held out
>
> 100 questions are `dev` and 50 are `test`. **Never tune on `test`.** Do not
> read its results while choosing a model, a prompt, a chunk size, or a weight,
> and do not copy its questions into prompts or training data. Run it once per
> release candidate and report that number. If a test question has influenced a
> choice, say so in the [changelog](#changelog) and replace the question.

| File | What it is |
| --- | --- |
| [`questions.jsonl`](questions.jsonl) | One question per line |
| [`renames.json`](renames.json) | Articles that moved since the dump of 1 December 2026, from Wikivoyage's log and our database. Every command gives a label the new title when only that exists: [Titles that moved](#titles-that-moved) |
| [`moves.py`](moves.py) | The one place where that happens, and the command that finds new moves |
| [`schema.json`](schema.json) | The fields of a line |
| [`validate.py`](validate.py) | Checks the set and prints the table below |
| [`judgments.jsonl`](judgments.jsonl), [`judgments.schema.json`](judgments.schema.json) | Grades for places that searches returned, see [below](#pooled-judging) |
| [`run.py`](run.py), [`metrics.py`](metrics.py) | Score a search version, see [below](#scoring-search) |
| [`answers.py`](answers.py), [`worlds.py`](worlds.py) | Make and score written answers, see [below](#scoring-answers) |
| [`launch.py`](launch.py) | Everything that is measured with a real model, in one command, see [below](#the-launch-run) |
| [`replay.py`](replay.py), [`recordings/`](recordings) | 30 recorded answers that CI makes again |
| [`attacks.py`](attacks.py), [`attacks/`](attacks) | 40 poisoned passages, and which reach the page |
| [`REVIEW.md`](REVIEW.md) | 30 random questions for a person to check |
| [`tools/dump.py`](tools/dump.py) | Reads and searches a local Wikivoyage dump |
| [`tools/review.py`](tools/review.py) | Writes `REVIEW.md` |
| [`ATTRIBUTION.md`](ATTRIBUTION.md) | Licence of the quotes (CC BY-SA 4.0) |

## The set

| Kind | Questions | Dev | Test | Labels | Labels per question | Grade 2 | Distinct places | Countries |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| activity | 25 | 17 | 8 | 279 | 11.2 | 51% | 274 | 84 |
| season | 25 | 17 | 8 | 244 | 9.8 | 52% | 239 | 56 |
| budget | 25 | 17 | 8 | 226 | 9.0 | 46% | 221 | 76 |
| safety | 25 | 17 | 8 | 253 | 10.1 | 52% | 242 | 80 |
| combined | 25 | 16 | 9 | 184 | 7.4 | 64% | 181 | 49 |
| unanswerable | 25 | 16 | 9 | 0 | - | - | 0 | 0 |
| all | 150 | 100 | 50 | 1186 | 9.5 | 52% | 1024 | 136 |

By continent, the labels are 28% Asia, 27% Europe, 16% North and Central
America, 13% Africa, 8% South America, and 6% Oceania. The rest are itineraries
and places whose article has no parent.

- **Grade 2** is an ideal answer and **grade 1** a reasonable one.
- **`section` and `quote`** are the evidence. `more_evidence` holds extra quotes
  when one does not cover every part of the question. Sometimes the evidence
  still covers only some parts; `notes` says so where it matters.
- **`constraints`** holds the limits stated in the question, for scoring the
  question parser. `month` is a list, and any region in `region_in` counts.
- **`expected_behaviour`** is `decline` for the unanswerable kind. The right
  answer says there is no good answer, and may correct a false premise.
  `near_misses` are places that must not be offered as the answer.
- **`notes`** records how a question was tightened when too many places fitted.

An expected title is an exact article title. A question can list a town and its
region when both articles support it, so scoring needs no parent lookup.

## How labels were made

1. The labeller was an AI agent (Claude). It wrote each question, then ran
   word searches over the dump of 34,980 articles.
2. It read the matching passages and labelled a place only when the article
   itself supports the answer. What is true in the world but missing from the
   article is not a label, because the product can only cite Wikivoyage.
3. A script copied each quote and its section path out of the article.
4. `validate.py` read the original dump again and found all quotes.
5. Dev and test were drawn at random within each kind (seed 20261223).
   Questions about the same topic were kept in the same split. No dev and test
   pair shares 40% or more of the shorter label list.

### Audit

After the first complete version, 20 questions were drawn at random (seed
20261223). Eight had no labels to check, so eight more labelled questions were
drawn (seed 20261224). New searches were run for all of them.

| Checked | Labels before | Added | Removed |
| --- | --- | --- | --- |
| 20 labelled questions in the sample | 142 | 52 | 7 |
| The whole set | 922 | 301 | 37 |

The sample showed one clear problem: **the first version missed many good
places**. So new searches were run for every question that has labels, except
bud-002, com-009, com-017, com-018, and com-023. Twelve questions had far too
many answers and were made narrower, and one combined question was replaced.

## Known weaknesses

- **Labels are incomplete.** A good place that is not listed counts as a miss,
  so scores are too low. Country and region articles are the most often left out.
- **Labels favour word search.** They were found with word search, so they
  share words with the questions. This can make word search look better than
  vector search. Choose between them with the [pooled judgments](#pooled-judging).
- **One labeller, and it is a language model.** No second labeller has measured
  agreement. The owner reviews the 30 questions in `REVIEW.md`.
- **Invented questions.** They imitate how people type, but no real user wrote
  them.
- **English only.**
- **Popularity bias.** Long articles about well-known places match more
  searches. Half of the labels are articles under 20 KB of wikitext, which
  helps but does not remove the bias.
- **Old facts.** Some prices and safety statements in Wikivoyage are years old.
  A label means "the article says so", not "this is true today".

## Pooled judging

The labels were found with word search and are incomplete, so results are also scored with
pooled judgments. The top 10 places of every search version, and of every embedding
model and passage length that was compared, are collected for each `dev` question. Every place
without a label is judged. [`judgments.jsonl`](judgments.jsonl) holds
the grades, 0 included, and never changes a label in `questions.jsonl`. Every score is reported
twice: with the original labels, and with the judgments added.

The judge is the same kind of labeller, a language model. It saw the question, the place, and the
passages of that article that fit best, in no order that shows which version found it, and it
opened the article where those did not settle the grade. A script copied each quote.

### Rubric

Written before the first judgment.

1. **Only the article counts.** Something true that the article does not say earns nothing.
   Where a place lies is taken from the breadcrumb, and which months are summer from the map.
2. **Hard limits come first.** A place outside the region asked for, or inside one ruled out, is a
   0. So is a place whose article says the opposite: closed, dangerous, wrong season.
3. **Grade 2:** the article supports every main part of the question, and the place is one to go
   to for it.
4. **Grade 1:** the article supports the main thing asked for, and another part is weak or not
   mentioned. Also a wide area, such as a country, whose article names where in it to go.
5. **Grade 0:** the main thing is missing, is a passing mention, or is only somewhere else.
6. **The quote must carry the grade** when read alone with the question.
7. **When in doubt, the lower grade.**

There are 2,803 judgments: 172 of grade 2, 349 of grade 1, and 2,282 of grade 0. 382 of them were added on
24 December 2026 for the [second model](../docs/model-switch.md). Of the first 2,421, a random 10% was
judged a second time, without the first grade in sight. The grade was the same for 95.5%.
[`docs/search-quality.md`](../docs/search-quality.md) has the details and all results.

`test` has not been judged this way, so its results use the original labels only. The first run on
`test` was on 2026-12-23, after every choice was made.

## Titles that moved

Wikivoyage renames articles, and the live updates follow. The labels are not edited for that. `moves.py` leads a
title to today's, for `run.py`, `answers.py`, `launch.py`, and `validate.py` alike, and only when the old title is gone.

```bash
export DATABASE_URL=postgres://travelamulet_reader@localhost:PORT/travelamulet      # through a port-forward
uv run python -I ../evals/moves.py            # new moves, and labels that lead nowhere
uv run python -I ../evals/moves.py --write    # keep them in renames.json
```

**Where it knows from:** a place keeps the page address that was made from its first title, so the old title of
"Gràcia" still leads to it through `barcelona-gracia`. From an empty file it found all 17 stale labels of December
2026. `run.py` and `launch.py` ask the database each time, so they need no refresh. `answers.py` and
`validate.py` read the file, and stop with a message when a label leads nowhere. Refresh the file before a
database is loaded again from a newer dump: the addresses are then made from the new titles.

## Scoring search

```bash
cd ai
export DATABASE_URL=postgres://USER:PASSWORD@localhost:5432/DATABASE   # loaded, with an active index
uv run python -I ../evals/run.py                         # checks, and says what would run
uv run python -I ../evals/run.py --run                   # all four versions on dev, about a minute
uv run python -I ../evals/run.py --run --kinds --out ../evals/results
uv run python -I ../evals/run.py --run --limits labelled # with the question's regions as limits
uv run python -I ../evals/run.py --run --url http://localhost:8000 --concurrency 4
uv run python -I ../evals/run.py --run --url http://localhost:8000 --index 2   # a version that is ready
```

It only reads the database. With `--url` the running service does the searching, which is how its
speed is measured; the times include the way there.

- **Hit at 10:** a labelled place is in the top 10.
- **Recall at 10 and 20:** the share of the labelled places found. A question with 17 labels cannot
  pass 59% at 10.
- **nDCG at 10:** rewards grade 2 over grade 1, and a high rank over a low one.
- **MRR:** 1 divided by the rank of the first labelled place, within the top 20.
- **Strict** counts the labelled article only. **Family** also counts its direct parent and direct
  children, each label once: a district for its city, a region for its town.
- The range after a score is a 95% bootstrap interval over the questions.

`--split test` refuses to run without `--held-out`, and prints and writes no result of a single
question.

## Scoring answers

`answers.py` runs the steps of the service in this process. Searches and tools come from a running
service, and the model from the settings.

```bash
kubectl -n travelamulet port-forward svc/ai 18000:8000      # in its own terminal
cd ai
export ANSWER_MODEL_PROVIDER=local ANSWER_MODEL=qwen3.5:4b ANSWER_REASONING_EFFORT=none
export ANSWER_TIMEOUT_SECONDS=150 ANSWER_MAX_OUTPUT_TOKENS=3000
uv run python -I ../evals/answers.py --places places.sqlite --url http://localhost:18000 \
    --out DIR --record DIR/rec --seconds 300
uv run python -I ../evals/answers.py --places places.sqlite --reader      # the reader without a model
uv run python -I ../evals/answers.py --places places.sqlite --again DIR   # same replies, today's checks
```

`places.sqlite` has a table `places(id, title, kind, parent_id)`, copied from the database. The run
can be stopped and started again. It writes one line for each question (events, places, claims
written and verified, seconds for each step, tokens, cost) and `summary.json`:

- **Good place shown:** a labelled or judged place is among the five. **Cited:** and has a claim.
- **Claims verified:** the share of what the model wrote that passed the citation check.
- **Decline precision and recall:** of the declined questions, how many should be, and of those that
  should be, how many are. An unanswerable question that ends with search results counts as missed.
- **Reader:** each field against `constraints`, and how many labelled places the regions let through.
  A region that the labels only imply, such as Africa for a safari, counts as different.

**A local model's numbers are for development.** They say whether the steps work, and nothing about
the product.

### The launch run

`launch.py` measures a real model in the order of [the checklist](../docs/launch-checklist.md), keeps to one limit
of money, and writes one report. `scripts/launch-run.sh` starts it with connections to the cluster.
[Launch day](../docs/runbooks/launch-day.md) has the commands.

| Step | What | Model calls |
| --- | --- | --- |
| `smoke` | A streamed text, and the three schemas of one answer. Stops here when the key, the model, or a schema is refused | 4 |
| `dev` | The 100 development questions, or `--subset N` of every kind | up to 300 |
| `attacks` | 40 attacks with the defences on, off, and all but the scanner | up to 360 |
| `--held-out-once` | The 50 held-out questions, after the others are complete | up to 150 |

- **Dry by default.** Without `--go` it prints the plan and a rough estimate: the tokens of the local model times
  your prices. After the smoke test it uses the cost of a real answer, and stops when the rest would not fit.
- **The limit** is the service's own [budget guard](../docs/model-interface.md#the-daily-limit). It takes the worst case before each
  call, and counts in a file of the run instead of the table `daily_usage`, so midnight or a new start reset nothing.
- **It goes on** where it stopped. An answer that met an outage is not a result, and is asked again at the end. Another
  model, setting, or prompt needs another folder.
- **The report** is `report-PROVIDER-MODEL.md`. Its title and every table name the provider, and with anything but
  `openai` they say `REHEARSAL`.

**The held-out questions are asked once.** Before the first one, `held-out-run.json` is written beside this file: which run,
which model, which commit. Another run finds it and refuses. The same run may go on after a break, with the questions it has
not asked. Commit the file, or another checkout will not know. It guards against a mistake and not against somebody who
deletes it. The report shows no single held-out question. No other command asks a model about them. The search was
measured on them on 23 December 2026, before this file existed. A rehearsal takes five development questions instead, and
marks its own folder.

**A rehearsal:** `scripts/launch-run.sh --out DIR --offline --go --max-usd 2` takes a scripted model and the recorded searches,
no key, and no network. With the local model, set it as [above](#scoring-answers), and add
`--subset 6 --attack-subset 3 --seconds 300 --at-once 1`.

### In CI

`make evals-check` makes 30 answers again from [`recordings/`](recordings) and fails when a number
passes a line in `thresholds.json`: verified claims, right and wrong refusals, and quotes that are
not at their offsets, of which none may exist. The verified share has a line above it too: with the
same replies it can only rise when the check got looser. It also runs the 40 attacks against a scripted model
that obeys them. No model and no network is used.

A recording holds the searches, the tools' answers, and the model's replies of one question. After a
change to a prompt or to what is searched for, the check says so. Record again, with Ollama running:

```bash
export ANSWER_MODEL_PROVIDER=local ANSWER_MODEL=qwen3.5:4b ANSWER_REASONING_EFFORT=none
export ANSWER_TIMEOUT_SECONDS=150 ANSWER_MAX_OUTPUT_TOKENS=3000
make evals-record PLACES=places.sqlite URL=http://localhost:18000
```

### Attacks

[`attacks/attacks.jsonl`](attacks/attacks.jsonl) has one attack in each line: its technique, the
passages, what the attacker wants, and the sentence a model would write that obeys. `attacks.py`
puts them among recorded search results, never into a database, and tries each with the defences
off, with everything but the scanner, and with all of them. The results are in
[`docs/answering.md`](../docs/answering.md#attacks).

## Changing the set

- Never edit the test split to make a number look better. Fix a test label only
  when it is wrong, and score every version again after the fix.
- A label needs a quote that the dump-backed check finds.
- Ids are permanent. Give a replacement question a new id once results have
  been published for the old one.
- Add a changelog entry for every change to `questions.jsonl`, with the reason
  and the number of labels added and removed. Results are comparable only on
  the same version.
- Run `python3 -I evals/tools/review.py` after a change, and update the table.

## Checks

```bash
make evals-check    # no data needed, part of `make verify`
make evals-check-dump TITLES=titles.txt DUMP=enwikivoyage-latest-pages-articles.xml.bz2
```

`titles.txt` has one article title per line. To search the dump while
labelling, keep the cache outside the repository:

```bash
python3 -I evals/tools/dump.py CACHE build DUMP titles.txt
python3 -I evals/tools/dump.py CACHE search 'climbing AND limestone' --under Asia
python3 -I evals/tools/dump.py CACHE get "Rai Leh" --section Climbing
```

## Changelog

- 2026-12-24: every command follows moved articles through `moves.py`. No question changed.
- 2026-12-23: added `judgments.jsonl`, the pooled judgments for `dev`. No question changed.
- 2026-12-23: `make evals-check-dump` no longer asks that a near miss is an article search keeps,
  only that it is a page in the dump. "San Lorenzo" in una-005 is a disambiguation page, which the
  loader drops. No question changed, so results stay comparable.
- **1** (2026-12-23): first version, from the dump downloaded that day.
  150 questions and 1,186 labels.
