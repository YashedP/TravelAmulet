---
title: "Search data"
description: "How Wikivoyage becomes places, passages, and vectors"
order: 6
---

# Search Data

Two Python commands fill the tables that search reads. `load` turns the English
Wikivoyage dump into places and passages. `embed` gives every passage a vector. Both
can be stopped, started again, and run twice without harm.

This is PostgreSQL only: it needs [pgvector](guides/postgresql.md). The Go API's
migration `009_search_data.sql` creates the tables, so the database has one history.

## The Data

```text
places ──< places (parent_id)           index_versions
  │                                       │  id 1  bge-small  retired
  │ 1:1                                   │  id 2  bge-base   active   <- search reads this
  ▼                                       │
article_versions                          ├── passage_vectors_1
  │ (place_id, revision_id)               └── passage_vectors_2
  ▼                                              ▲
passages ────────────────────────────────────────┘ passage_id
```

| Table | One row is |
| --- | --- |
| `places` | An article: title, address, kind, parent, country, coordinates, and a breadcrumb such as `Europe > Greece > Dodecanese > Kalymnos`. The id is `wv-` and Wikivoyage's page id, so it is the same in every database and survives a rename. The database adds `slug`, the [page address](public-api.md#places) |
| `article_versions` | The revision whose passages are stored now, with a hash over them |
| `passages` | A piece of one section, with its path (`See > Museums`), position, text, token count, and `search_text` for word search. Words in the title weigh most, then the section, the breadcrumb, and the text |
| `index_versions` | One set of vectors: model, dimensions, distance, and status |
| `passage_vectors_<id>` | A passage's vector in that version |

A passage's id comes from its page and from everything the model reads: breadcrumb,
section path, and text. The same passage has the same id everywhere, and a changed
passage is a new one.

### One Table Per Index Version

- **A vector column has one length.** Models differ (384, 768, 1,024), and an HNSW
  index covers one length only.
- **A new model is built beside the old one** while search goes on. Activating it
  changes rows in `index_versions` in one transaction, so a search sees the old set
  or the new one. Switching back works the same way.
- **Dropping an old set** is `DROP TABLE`: no long delete and no bloat.

```text
building -> ready -> active -> retired -> (build again) -> ready
              ^        |
              +--------+  activate NEW --keep-old
```

The schema holds the rule. A unique index allows one active version at most, and a
trigger refuses a commit that leaves none once one was active. `activate` also refuses
a version with missing vectors. A retired version stops receiving updates, so `build`
completes it before it can be active again. With `--keep-old` the version that was replaced stays
`ready` instead: live updates go on filling it, and switching back takes no build.

**Nothing is written past a switch.** A page's transaction locks `index_versions` in `SHARE` mode, and so
waits for a switch and is waited for by one. Under that lock it looks at the versions again. When one has
joined while the model ran, the page is done again with it. `activate` counts the missing vectors
under its own lock, after every page that was being written.

**The index is built with `CREATE INDEX CONCURRENTLY`.** A plain one lets nobody write to the table until it
is done. A page is written to all versions at once, so every edit would wait, also in the active version.

### The Vector Index

HNSW with cosine distance, `m = 16`, and `ef_construction = 128`. The vectors are stored
as `halfvec`, 2 bytes per number instead of 4.

Measured over all 402,831 vectors with the 100 `dev` questions of [`evals/`](../evals),
against an exact scan. An exact scan takes about 100 ms.

| `hnsw.ef_search` | Of the true top 10, found | Of the true top 50, found | Median time |
| --- | --- | --- | --- |
| 50 | 92.6% | 86.0% | 3 ms |
| 100 | 96.3% | 92.7% | 5 ms |
| 200 | 98.4% | 96.6% | 10 ms |
| 400 | 98.9% | 98.4% | 19 ms |

- **`ef_search = 200`** is the value to start with in search. pgvector's default of 40
  also caps how many rows one search returns.
- **`ef_construction = 128`** found 0.5 to 1.4 points more than the default 64 at every
  setting, and costs time only while building. A larger `m` would grow the index, which
  has to fit in a small server's memory, so `m` stays at the default. It was not measured.
- **`halfvec`** kept 99.85% of the true top 10 in a sample of 4,000 passages. The index is
  still 450 MB.

## Commands

The API's migrations must have run. Without `--apply`, `load` only counts.

```bash
cd ai && uv sync
export DATABASE_URL=postgres://USER:PASSWORD@localhost:5432/DATABASE

uv run python -I -m travelamulet_ai.load DUMP.xml.bz2 --titles-out titles.txt
uv run python -I -m travelamulet_ai.load DUMP.xml.bz2 --apply

uv run python -I -m travelamulet_ai.embed build --coreml    # the GPU of a Mac
uv run python -I -m travelamulet_ai.embed list
uv run python -I -m travelamulet_ai.embed activate 1
uv run python -I -m travelamulet_ai.embed activate 2 --keep-old  # the old one stays ready
uv run python -I -m travelamulet_ai.embed retire 1          # live updates stop filling it
uv run python -I -m travelamulet_ai.embed drop 1            # not the active one
```

For a database in the cluster, forward its port first and use `localhost`:
`kubectl -n platform port-forward svc/postgres 5432:5432`. If the connection breaks,
run the same command again: `load` skips what is stored and `embed` continues with the
passages that have no vector. A break loses one batch at most.

`build` continues the newest version of its model. `--new` starts another version and
`--model` picks another model. The index build uses `--index-memory` (256 MB by
default) inside the database server. In the cluster a process may have 384 MB, and more than 300
fails with "out of memory". Too little makes the build slow, not wrong. These commands switch off the
role's time limit for themselves.

### One Library For Questions And Passages

`fastembed` runs the model with ONNX in both places: on the CPU for a question, and on
the GPU of a Mac (`--coreml`) for the bulk run. Torch is not needed anywhere. The two
paths gave the same vectors for 1,000 real passages: the lowest cosine similarity was
0.999997. `pytest -m real_model` repeats the check on a small set.

The bge models want an instruction in front of a question and none in front of a
passage. `embed_query` adds it. Embed a question no other way.

## How A Page Update Flows

`save_articles` stores the articles it is given. The loader calls it with 200 at a time.

1. Lock the place. A revision older than the stored one stops here, so an old dump never
   overwrites a live update.
2. Same passages as stored: only the revision number moves.
3. Otherwise, in the same transaction: delete the passages that are gone, renumber the
   ones that stayed, and insert the new ones. Readers see the old article or the new one.
4. A passage that stayed keeps its vectors in every index version. A deleted one takes
   its vectors along.
5. `embed build` finds the new passages, because they have no vector. Until then only
   word search finds them.

The hash is over the passages and not the wikitext, so a better cleaner also replaces
articles whose revision is the same, and an edit that changes only markup costs nothing.

A live update calls it with one article: [Live updates](live-updates.md#the-worker). It embeds the
new passages in the same transaction, so step 5 is only for the full load.

**The loader never deletes a place,** because a dump can be older than a live update.

## Text That Speaks To A Model

Anyone can edit Wikivoyage, also to write instructions for the language model that will read it.
`scan.py` looks for such wording in every passage it loads, and `passage_flags` holds what it
found, with the reasons and the scanner's version. The row leaves with its passage. The answers
scan again what they are about to read, so a passage that was stored before the scanner
existed is caught too: [Answering](answering.md#text-that-speaks-to-a-model).

**The same table holds passages that only point elsewhere,** such as "See the Districts articles for
listings.", with the reason `stub`. A question about hotels matches their heading, and they say
nothing about hotels. `wikivoyage/stubs.py` has the patterns, and every sentence of a passage has to fit
one. "See the warning on the Mali page" is not a stub. The passages stay in the database. There are
138 among 402,972: [what leaving them out does](search-quality.md#passages-that-only-point-elsewhere).

After a change to the scanner or these patterns, raise `SCANNER_VERSION` and scan what is stored:

```bash
uv run python -I -m travelamulet_ai.rescan            # counts, and names what it found
uv run python -I -m travelamulet_ai.rescan --apply    # replaces the flags
```

## From Wikitext To Passages

### What Is Kept

Redirects, disambiguation pages, other namespaces, and the site's own index pages are
dropped. Every other article is kept. Its status template decides the kind:

| Template ends in | Kind |
| --- | --- |
| `continent`, `country`, `region`, `city`, `district`, `park`, `itinerary`, `topic` | the same word |
| `ruralarea`, and `{{extraregion}}` | `region` |
| `event` | `topic` |
| `airport`, `station`, `diveguide`, `phrasebook`, or no status template | `other` |

`places.status_template` keeps the original, such as `usablecity`.

- **Parent:** `{{IsPartOf}}`, or else the topic, itinerary, or phrasebook parent.
  Redirects are followed.
- **Country:** the nearest country up the chain. Wikivoyage has no country above some
  territories, so `places.py` lists them: Puerto Rico counts as its own country, Hawaii
  as the United States.
- **Coordinates:** `{{geo}}`, or else the median of the listings' coordinates.

### Cleaning

`mwparserfromhell` parses the text; `clean.py` turns the result into lines.

- Links become their label, and headings become the section path.
- Listings become a sentence: name, address, directions, description, hours, check-in,
  and price. Phone numbers, web addresses, and email addresses are left out.
- Climate charts, region lists, price ranges, warnings, info boxes, units, and currencies
  are written out as text.
- Each table row becomes a line that names its columns:
  `From Pattaya: 07:00; From Ko Lan: 06:30`.
- Files, galleries, maps, references, comments, route boxes, and every template not
  named in `clean.py` are dropped.

### Splitting

A passage has at most 300 words and 512 tokens, the most bge reads. It never crosses a
top-level heading. A longer section is divided evenly at line and sentence ends, and a
passage that continues a paragraph repeats up to 40 words of it. Neighbouring
subsections under 150 words share a passage, with their headings as lines. "See also" is
left out. Many sections are short, so the average passage is well under 200 words.

### Known Gaps

- **Exchange rates, "See also" hatnotes, and population figures** are dropped. The last
  come from Wikidata and are not in the dump.
- **Broken markup** in an article can leave a stray `|` or a lost listing. In a sample of
  6,000 articles, about 50 lines had such leftovers.
- **Templates in the middle of a sentence** that are not in `clean.py` leave a gap.
- **Wide tables with merged cells** lose the link between a value and its column.
- **Median coordinates** of a region or itinerary can lie where nothing is.
- **Very short sections** ("Buy: local handicrafts.") are passages too. Only those that merely
  [point elsewhere](#text-that-speaks-to-a-model) are left out of search.

## Measured

On 23 December 2026, with the dump of 1 December 2026, on an Apple M3 Pro shared with
other work, and PostgreSQL 19 in a container with its data in memory.

| Loading | |
| --- | --- |
| Pages read | 81,134 |
| Skipped | 34,248 redirects, 11,906 outside the article namespace, 2,268 disambiguation, 25 index or site pages |
| Articles kept | 32,687 |
| By kind | 21,986 city, 4,691 region, 2,003 park, 1,278 topic, 1,127 district, 777 other, 597 itinerary, 221 country, 7 continent |
| With a country, with coordinates | 30,352 and 31,192 |
| Parent named but not found | 35 |
| Passages, words | 402,831 and 47.8 million, 119 words on average |
| Time to load, and to run again | 153 s and 107 s, with 9 processes |

| Embedding with bge-small | |
| --- | --- |
| Apple GPU (`--coreml`) | 402,831 passages in 1,909 s, 211 per second. The first and longest passages ran at 122 per second |
| CPU of the same Mac, while busy | 32 per second |
| Index build, one process | 583 s with 512 MB, and 219 s with 640 MB, which holds the whole graph. On the cluster, with 256 MB and edits going on, 2,721 s |

| Size | Total | Per 1,000 passages |
| --- | --- | --- |
| Passages with word search | 920 MB | 2.4 MB |
| One bge-small index version | 815 MB | 2.1 MB |
| Whole database | 1,775 MB | 4.6 MB |

A model with 768 dimensions needs roughly twice the space per version.
