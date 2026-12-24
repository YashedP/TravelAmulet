# TravelAmulet

Ask in plain English where to go, and get a few specific places with sources you can check.
Live at <https://travelamulet.yashjani.com>.

[![The home page: a question box beside the usual daytime highs of fourteen cities](https://raw.githubusercontent.com/YashedP/TravelAmulet-Frontend/main/design/content-pages-2026-12-24/home-1440.png)](https://travelamulet.yashjani.com)

It searches all of [English Wikivoyage](https://en.wikivoyage.org), follows its edits as they are
made, and adds the usual weather and the US travel advisory. This repository holds the API, the
search, the live updates, and the cluster they run on. The website is in
[YashedP/TravelAmulet-Frontend](https://github.com/YashedP/TravelAmulet-Frontend).

**Today every answer is search only:** places with the passages that match. Written answers, with a
quote behind every claim, are built and tested and wait for a language model to be connected.

## How it fits together

```mermaid
flowchart TB
  visitor([Visitor]) --> cf["Cloudflare and its tunnel"] --> traefik[Traefik]

  subgraph cluster["Kubernetes (k3s): one virtual machine, one laptop"]
    traefik --> web["Website<br>Next.js"]
    traefik --> api["API<br>Go"]
    web --> api
    api -- "through Traefik" --> ai["Search and answers<br>Python"]
    api --> db[("PostgreSQL<br>pgvector")]
    ai --> db

    reader["Reader"] --> kafka[["Kafka"]]
    kafka --> filter["Filter and fetch"] --> db
    db -- outbox --> relay["Relay"] --> kafka
    kafka --> worker["Embedding workers<br>0 to 2"] --> db
  end

  feed([Wikimedia's live feed]) --> reader
  sources([Open-Meteo, US State Department]) --> ai
  ai -. "at launch" .-> model([Language model])
  cluster -. telemetry .-> mon["Prometheus, Loki,<br>Tempo, Grafana"]
```

| Part | What it is for, and why |
| --- | --- |
| Go API ([`cmd/`](cmd), [`internal/`](internal)) | Everything a visitor reaches: questions, places, accounts, limits. One small binary that streams answers |
| Python service ([`ai/`](ai)) | Search, tools, and written answers, because the models' libraries are in Python |
| PostgreSQL with pgvector | Words, vectors, places, and accounts in one database, so a page changes in one transaction |
| Two searches and a re-ranker | Words find names, vectors find meaning, and a second small model puts the best 20 passages in order |
| Fixed steps (LangGraph) | The tools follow from the question alone. An agent would choose them after reading text that strangers can edit |
| Kafka ([`events/`](events)) | Holds the feed of every wiki, 41 events a second, so that slow readers fall behind without losing any. [Wikivoyage alone would not need it](docs/live-updates.md#why-kafka) |
| Outbox and relay | A change and the message about it are stored together, so a crash between them loses neither |
| KEDA | Starts embedding workers when pages wait, and stops them when none do |
| Argo CD, Argo Rollouts ([`deploy/`](deploy)) | Git says what runs. A new version gets 10% of the requests, is compared with the old one, and is taken back if it is worse |
| OpenTelemetry | One request can be followed through both services |

## Measured

On the live cluster on 23 and 24 December 2026, without a language model unless it says so.

| | Result | Keep in mind |
| --- | --- | --- |
| [Search quality](docs/search-quality.md), 84 development questions | A good place is in the top ten for **89%** (95% interval 82 to 95) | Search was tuned on these. AI models wrote the questions and judged the places |
| Search quality, 41 held-out questions | **80%** (68 to 93) | Run once, after every choice was made. The range is wide |
| [From an edit to search](docs/live-updates.md#measured) | Half within **7 seconds**, 95% within 16 | 61 edits in four quiet hours |
| [Load](docs/load-test.md), questions | **150 a minute**, 95% with places within 2.9 s | The most that was tried, for 75 seconds, with twelve repeated questions. Above about 50 some skip the re-ranker |
| Load, page reads | **80 a second**, 95% within 90 ms | Also the most that was tried |
| Questions [while 5,700 changed pages were embedded](docs/load-test.md#while-the-workers-are-busy) | 33 of 71 took over 3 seconds, and 7 of them showed no places | The weakest spot today |
| [Failure drills](docs/failure-drills.md): AI service, PostgreSQL, Kafka, Wikimedia, laptop, tunnel, and ingress taken away, one at a time | **No edit lost.** A killed process is back within seconds. With Kafka away for 16 minutes, visitors noticed nothing | Light traffic. Processes were killed. No machine lost its power and no disk failed |
| [The laptop lost](docs/failure-drills.md#5-the-laptop-goes-away), which runs the website and the AI service | Both return on the virtual machine in **about a minute and a half** | An estimate. The drill measured 38 s, but the laptop's network stayed up. Answers then take 3.3 s instead of 1.4 (half of them), new edits wait, and nothing moves back by itself |
| [Earlier failure tests](docs/live-updates.md#failure-tests): the pipeline's parts and Kafka killed | **No edit lost**, back within 3 to 47 seconds | Processes only, here too |
| [40 prompt-injection attacks](docs/answering.md#attacks) | 36 succeed with the defences off, **5 with them on** | A scripted worst case: a model that obeys everything it reads. The same authors wrote the attacks and the defences |
| [A good release](docs/releases.md#the-proofs) | Promoted by itself in about **7 minutes** | An earlier good one was taken back wrongly, which led to comparing with the old version |
| A release made to fail 30% of requests | Taken back by itself after **2 min 18 s** (API) and 3 min (AI) | 3 of 65 page visits failed meanwhile |

## Not claimed

- **High availability.** There is one Kafka broker and one database, without a backup. Nothing takes over when their machine
  fails: the site survives the loss of the laptop, and not that of the virtual machine.
- **Exactly-once delivery.** Messages can arrive twice. Applying one twice changes nothing.
- **Written answers in production.** No model is connected. What was measured with a small local model is in
  [Answering](docs/answering.md#measured).
- **That a source is right.** A plain lie in a Wikivoyage article looks like any other sentence.

## How it was built

Designed and directed by the owner, with a written plan, gates between its phases, and measured acceptance
tests. AI coding agents wrote the code, as the commit history shows.

## Run it

You need Go, Docker, and [uv](https://docs.astral.sh/uv/).

```bash
make setup                             # writes .env with generated development keys
make run                               # everything, API at http://localhost:8090
curl http://localhost:8090/v1/hello    # names and versions of both services
```

Without containers, run `make run-ai` and `make run-native` in two terminals. The database starts empty:
[Search data](docs/search-data.md#commands) says how to load the guide.

The API reference is at `/docs/api/` while the server runs, and
`/docs/session/` covers browser sessions outside production.

```bash
make tools    # once: the pinned Go tools
make verify
```

`make verify` checks both services: Go tests with the race detector and
coverage, vulnerability scan, linters, generated API contracts, Compose and
Kubernetes files, the AI service's lint, format, and tests, and both container
images. Tests never call a paid or external API.

A merge to `main` publishes the images and moves the branch `deployed`, which Argo CD follows. A change
of the docs starts no release.

## Read more

| | |
| --- | --- |
| [Answering](docs/answering.md) | From a question to an answer, the safeguards, and the attacks |
| [Search quality](docs/search-quality.md), [Search data](docs/search-data.md) | How search was measured, and how the guide is stored |
| [Live updates](docs/live-updates.md) | From an edit to search, and what happens when a part dies |
| [Reliability](docs/reliability.md), [Failure drills](docs/failure-drills.md), [Load test](docs/load-test.md), [Releases](docs/releases.md) | Targets, limits, what happens when a part dies, and how a bad version is taken back |
| [Platform](docs/platform.md), [Deployment](docs/guides/deployment.md), [Runbooks](docs/runbooks/_index.md) | The cluster, and what to do when something breaks |
| [Public API](docs/public-api.md), [Climate and advisory tools](docs/tools.md), [Model interface](docs/model-interface.md) | The parts, one by one |
| [`evals/`](evals) | The 150 questions and the 40 attacks |

Several of these end with a section on when I would not build it this way.

## Credits

- The original TravelAmulet was a 2024 hackathon project by a team including
  Joseph Helfenbein:
  [josephHelfenbein/travel-amulet](https://github.com/josephHelfenbein/travel-amulet).
  This repository is a new build of the idea.
- Travel text comes from [Wikivoyage](https://www.wikivoyage.org/) and its
  contributors under
  [CC BY-SA 4.0](https://creativecommons.org/licenses/by-sa/4.0/). Excerpts in `evals/` stay under that
  licence ([attribution](evals/ATTRIBUTION.md)).
- Weather comes from [Open-Meteo](https://open-meteo.com) under
  [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/).
- Travel advisories come from the [US Department of State](https://travel.state.gov).
