---
title: "Answering"
description: "How a question becomes an answer, and what keeps it honest"
order: 7
---

# Answering

How the AI service turns a question into an answer. The steps that write are not merged yet. This
page describes the two parts that are.

## Reading The Question

`answers/reading.py` turns a question into a `Reading`: months, regions to stay in and to stay out
of, budget, length, traveller, weather, and whether a travel guide can answer it at all.

`regions.py` turns names into articles that search can be limited to. It knows every place, the
names people use ("SE Asia", "the Med"), and areas that Wikivoyage has an article but no
hierarchy for, such as the Alps. Those are lists of articles in `search/filters.py`.

| On the 100 development questions, without a model | |
| --- | --- |
| Region to stay out of | 12 of 13 |
| Month | 29 of 30 |
| Budget in numbers, budget in words, length | 6 of 6, 19 of 19, 7 of 7 |
| Traveller | 21 of 23 |
| Labelled good places that are still inside the regions read | 825 of 830 |

The rules were written while looking at these questions, so expect less from new ones.

## Text That Speaks To A Model

`scan.py` finds wording that is meant for a language model. On all 402,831 passages it flags 20,
and none of them is an attack: a mistyped link, hidden characters, and three phrases that sound
like orders. Losing those is cheap.
