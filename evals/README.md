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
| [`schema.json`](schema.json) | The fields of a line |
| [`validate.py`](validate.py) | Checks the set and prints the table below |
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
  vector search. Do not choose between them on this set before pooled judging.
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

## Correcting results later

When search exists, use pooled judging:

1. Take the top 10 of every search version for each `dev` question.
2. Judge every place that has no label, without knowing which version found it,
   by the same rule: the article must support it, with a quote.
3. Add the good ones as labels and score all versions again.
4. Do the same for `test` once, just before the final report.

Report scores before and after pooling, and the number of labels added.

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

- **1** (2026-12-23): first version, from the dump downloaded that day.
  150 questions and 1,186 labels.
