"""Score a search version on the questions, and write the results.

    cd ai
    export DATABASE_URL=postgres://...                                    # a loaded database
    uv run python -I ../evals/run.py                                      # what would run
    uv run python -I ../evals/run.py --run                                # all four, on dev
    uv run python -I ../evals/run.py --run --versions hybrid --out DIR    # one, with files
    uv run python -I ../evals/run.py --run --url http://localhost:8000    # through the service

It only reads. Without --run it checks the files and the database and stops. The searches run in
this process, or in the service at --url; the database is needed either way, for the place tree.
"""

import argparse
import asyncio
import json
import os
import sys
import time
import urllib.request
from collections.abc import Awaitable, Callable, Container
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE / "tools")]
import psycopg
from opentelemetry.sdk.metrics import MeterProvider
from opentelemetry.sdk.trace import TracerProvider
from psycopg_pool import AsyncConnectionPool
from travelamulet_ai.local_models import LocalModels
from travelamulet_ai.search.engine import Query, SearchEngine, Version
from travelamulet_ai.search.filters import Filters, UnknownRegionError
from travelamulet_ai.search.rerank import CrossEncoder

import metrics
from validate import load

NAMES = {
    "hit_10": "Hit at 10",
    "recall_10": "Recall at 10",
    "recall_20": "Recall at 20",
    "ndcg_10": "nDCG at 10",
    "mrr": "MRR",
}
LABEL_SETS = ("original", "pooled")
MATCHES = ("strict", "family")

Search = Callable[[Query], Awaitable[dict]]


def follow_renames(
    questions: list[dict], judgments: list[dict], titles: Container[str]
) -> tuple[list[dict], list[dict]]:
    """Give the labels the titles that this database has. A page keeps its content when it moves.

    `renames.json` is Wikivoyage's own list of moves, so nobody chooses a place here.
    """
    renames = json.loads((HERE / "renames.json").read_text(encoding="utf-8"))

    def now(title: str) -> str:
        new = renames.get(title, title)
        return new if title not in titles and new in titles else title

    renamed = []
    for question in questions:
        limits = {
            name: [now(title) for title in value] if name.startswith("region_") else value
            for name, value in question["constraints"].items()
        }
        expected = [label | {"title": now(label["title"])} for label in question["expected"]]
        renamed.append(question | {"constraints": limits, "expected": expected})
    return renamed, [judgment | {"title": now(judgment["title"])} for judgment in judgments]


def grades(questions: list[dict], judgments: list[dict]) -> dict[str, dict[str, dict[str, int]]]:
    """Grades per label set and question. A judgment never replaces an original label."""
    original = {q["id"]: {e["title"]: e["grade"] for e in q["expected"]} for q in questions}
    pooled = {key: dict(labels) for key, labels in original.items()}
    for judgment in judgments:
        if judgment["id"] in pooled:
            pooled[judgment["id"]].setdefault(judgment["title"], judgment["grade"])
    return {"original": original, "pooled": pooled}


def unjudged(titles: list[str], labels: dict[str, int]) -> int:
    return sum(title not in labels for title in titles[: metrics.CUT])


def evaluate(
    questions: list[dict],
    rankings: dict[str, list[str]],
    labels: dict[str, dict[str, dict[str, int]]],
    parents: dict[str, str | None],
) -> dict[str, dict[str, dict[str, float]]]:
    """Every metric for every answerable question, keyed by "label set / match", then id."""
    matchers = {"strict": metrics.strict, "family": metrics.family_of(parents)}
    return {
        f"{name} / {match}": {
            q["id"]: metrics.score(rankings[q["id"]], labels[name][q["id"]], matchers[match])
            for q in questions
            if q["expected"]
        }
        for name in LABEL_SETS
        for match in MATCHES
    }


def summarise(questions: list[dict], scores: dict[str, dict[str, float]]) -> dict[str, dict]:
    """The mean and its interval, per kind of question and for all of them."""
    kinds = {q["id"]: q["kind"] for q in questions}
    summary = {}
    for kind in ["all", *dict.fromkeys(kinds[key] for key in scores)]:
        chosen = [score for key, score in scores.items() if kind in ("all", kinds[key])]
        summary[kind] = {"questions": len(chosen)} | {
            name: {
                "mean": round(metrics.mean([score[name] for score in chosen]), 4),
                "interval": [
                    round(end, 4) for end in metrics.interval([score[name] for score in chosen])
                ],
            }
            for name in NAMES
        }
    return summary


def table(results: list[dict], where: str, kinds: bool = False) -> str:
    rows = [["Version", "Kind", "Questions", *NAMES.values()]]
    rows.append(["---"] * len(rows[0]))
    for result in results:
        for kind, summary in result["summary"][where].items():
            if kind != "all" and not kinds:
                continue
            cells = [
                f"{summary[name]['mean']:.0%} ({summary[name]['interval'][0]:.0%} to "
                f"{summary[name]['interval'][1]:.0%})"
                if name.startswith(("hit", "recall"))
                else f"{summary[name]['mean']:.2f} ({summary[name]['interval'][0]:.2f} to "
                f"{summary[name]['interval'][1]:.2f})"
                for name in NAMES
            ]
            rows.append([result["version"], kind, str(summary["questions"]), *cells])
    return "\n".join(f"| {' | '.join(row)} |" for row in rows)


def percentile(values: list[float], share: float) -> float:
    ordered = sorted(values)
    return ordered[min(int(len(ordered) * share), len(ordered) - 1)]


def spread(values: list[float]) -> dict[str, float]:
    return {"p50": percentile(values, 0.5), "p95": percentile(values, 0.95)}


async def search_all(
    questions: list[dict], version: Version, options: argparse.Namespace, search: Search
) -> dict[str, dict]:
    """Ask every question, `--concurrency` at a time."""
    turns = asyncio.Semaphore(options.concurrency)

    async def ask(question: dict) -> tuple[str, dict]:
        limits = question["constraints"] if options.limits == "labelled" else {}
        region_in = list(limits.get("region_in", []))
        region_not_in = list(limits.get("region_not_in", []))
        unknown: list[str] = []
        async with turns:
            while True:
                query = Query(
                    question["question"],
                    version,
                    Filters(region_in, region_not_in),
                    places=metrics.DEEP_CUT,
                    rerank=options.rerank,
                    index=options.index,
                )
                started = time.perf_counter()
                try:
                    answer = await search(query)
                    break
                except UnknownRegionError as error:
                    unknown += error.names
                    region_in = [name for name in region_in if name not in error.names]
                    region_not_in = [name for name in region_not_in if name not in error.names]
            answer["seconds"] = time.perf_counter() - started
        if unknown:
            answer["unknown_regions"] = unknown
        return question["id"], answer

    return dict(await asyncio.gather(*(ask(question) for question in questions)))


def over_http(url: str) -> Search:
    def post(query: Query) -> dict:
        body = {
            "query": query.text,
            "version": query.version.value,
            "limit": query.places,
            "rerank": query.rerank,
            "index": query.index,
            "filters": {
                "region_in": list(query.filters.region_in),
                "region_not_in": list(query.filters.region_not_in),
            },
        }
        request = urllib.request.Request(  # noqa: S310 - the operator's own URL
            f"{url.rstrip('/')}/v1/search",
            json.dumps(body).encode(),
            {"Content-Type": "application/json"},
        )
        try:
            with urllib.request.urlopen(request, timeout=30) as response:  # noqa: S310
                return json.load(response)
        except urllib.error.HTTPError as error:
            if error.code == 422 and "unknown_regions" in (problem := json.load(error)):
                raise UnknownRegionError(problem["unknown_regions"]) from None
            raise

    return lambda query: asyncio.to_thread(post, query)


def in_process(engine: SearchEngine) -> Search:
    async def search(query: Query) -> dict:
        return asdict(await engine.search(query))

    return search


async def run(options: argparse.Namespace, questions: list[dict], judgments: list[dict]) -> None:
    database = os.environ["DATABASE_URL"]
    async with await psycopg.AsyncConnection.connect(database) as connection:
        cursor = await connection.execute(
            "SELECT p.title, parent.title FROM places p LEFT JOIN places parent "
            "ON parent.id = p.parent_id"
        )
        parents = dict(await cursor.fetchall())
        cursor = await connection.execute(
            "SELECT id, model FROM index_versions "
            "WHERE CASE WHEN %(id)s::bigint IS NULL THEN status = 'active' ELSE id = %(id)s END",
            {"id": options.index},
        )
        index = await cursor.fetchone()
    say(f"{len(parents):,} places, index: {index}")
    questions, judgments = follow_renames(questions, judgments, parents)
    labels = grades(questions, judgments)
    missing = {t for q in questions for t in labels["pooled"][q["id"]] if t not in parents}
    if missing:
        raise SystemExit(f"error: labelled places that are not in the database: {sorted(missing)}")
    if not options.run:
        say(f"would ask {len(questions)} {options.split} questions with {options.versions}")
        say("Nothing was run. Add --run.")
        return

    async with AsyncConnectionPool(
        database, min_size=2, max_size=2 * options.concurrency, open=False
    ) as pool:
        if options.url:
            search = over_http(options.url)
        else:
            engine = SearchEngine(
                pool,
                LocalModels(""),
                CrossEncoder(),
                TracerProvider(),
                MeterProvider(),
            )
            search = in_process(engine)
        results = []
        for version in options.versions:
            say(f"{version} ...")
            answers = await search_all(questions, version, options, search)
            results.append(report(version, options, questions, answers, labels, parents, index))
    show(results, options)


def report(
    version: Version,
    options: argparse.Namespace,
    questions: list[dict],
    answers: dict[str, dict],
    labels: dict,
    parents: dict,
    index: tuple | None,
) -> dict:
    rankings = {key: [place["title"] for place in a["places"]] for key, a in answers.items()}
    scores = evaluate(questions, rankings, labels, parents)
    top = {key: a["places"][0]["score"] if a["places"] else 0.0 for key, a in answers.items()}
    seconds = [answer["seconds"] for answer in answers.values()]
    declined = {q["id"] for q in questions if q["expected_behaviour"] == "decline"}
    result = {
        "version": version.value,
        "split": options.split,
        "limits": options.limits,
        "rerank": options.rerank if version is Version.HYBRID_RERANK else None,
        "index": {"id": index[0], "model": index[1]} if index else None,
        "date": datetime.now(UTC).isoformat(timespec="seconds"),
        "concurrency": options.concurrency,
        "seconds": spread(seconds),
        # What the service itself measured, without the way there.
        "stage_seconds": {
            stage: spread([a["stage_seconds"][stage] for a in answers.values()])
            for stage in next(iter(answers.values())).get("stage_seconds", {})
        },
        "summary": {where: summarise(questions, found) for where, found in scores.items()},
        "unjudged_in_top_10": sum(
            unjudged(rankings[q["id"]], labels["pooled"][q["id"]])
            for q in questions
            if q["expected"]
        ),
        "top_score": {
            name: {
                f"p{share:.0%}".rstrip("%"): round(percentile(values, share), 4)
                for share in (0.1, 0.5, 0.9)
            }
            for name, values in {
                "answerable": [s for key, s in top.items() if key not in declined],
                "unanswerable": [s for key, s in top.items() if key in declined],
            }.items()
        },
    }
    # The held-out split stays held out: nothing here says which question failed.
    if options.split == "dev":
        result["questions"] = {
            q["id"]: {
                "places": [
                    [place["title"], round(place["score"], 4)]
                    for place in answers[q["id"]]["places"]
                ],
                "scores": {
                    where: {name: round(value, 4) for name, value in found[q["id"]].items()}
                    for where, found in scores.items()
                    if q["id"] in found
                },
                "unknown_regions": answers[q["id"]].get("unknown_regions", []),
            }
            for q in questions
        }
    return result


def show(results: list[dict], options: argparse.Namespace) -> None:
    for where in results[0]["summary"]:
        say(f"\n### {where}\n\n{table(results, where, options.kinds)}")
    say("\n### Time and top scores\n")
    say("| Version | p50 | p95 | Top score, answerable | Top score, unanswerable | Not judged |")
    say("| --- | --- | --- | --- | --- | --- |")
    for r in results:
        scores = [
            " / ".join(f"{value:.3f}" for value in r["top_score"][name].values())
            for name in ("answerable", "unanswerable")
        ]
        say(
            f"| {r['version']} | {r['seconds']['p50']:.2f} s | {r['seconds']['p95']:.2f} s | "
            f"{scores[0]} | {scores[1]} | {r['unjudged_in_top_10']} |"
        )
    say("\nTop scores are the 10th, 50th, and 90th percentile.\n")
    say("Stages, p50 / p95 in ms:")
    for r in results:
        stages = (
            f"{stage} {found['p50'] * 1000:.0f} / {found['p95'] * 1000:.0f}"
            for stage, found in r["stage_seconds"].items()
        )
        say(f"- {r['version']}: {', '.join(stages)}")
    if options.out:
        options.out.mkdir(parents=True, exist_ok=True)
        for r in results:
            path = options.out / f"{r['split']}-{r['version']}-{r['limits']}.json"
            path.write_text(json.dumps(r, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
            say(f"wrote {path}")


def say(line: str) -> None:
    sys.stdout.write(f"{line}\n")
    sys.stdout.flush()


def main() -> None:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--run", action="store_true", help="really search")
    parser.add_argument("--versions", nargs="+", type=Version, default=list(Version))
    parser.add_argument("--split", choices=("dev", "test"), default="dev")
    parser.add_argument(
        "--held-out",
        action="store_true",
        help="needed for --split test: this is the one final run, and nothing is tuned after it",
    )
    parser.add_argument(
        "--limits",
        choices=("text", "labelled"),
        default="text",
        help="labelled: the regions in the question's constraints, as a perfect parser would",
    )
    parser.add_argument("--rerank", type=int, default=Query("").rerank)
    parser.add_argument("--concurrency", type=int, default=1)
    parser.add_argument("--url", help="a running AI service, instead of searching in this process")
    parser.add_argument(
        "--index", type=int, help="an index version that is ready, instead of the active one"
    )
    parser.add_argument("--kinds", action="store_true", help="show every kind of question")
    parser.add_argument("--out", type=Path, help="folder for one JSON file per version")
    options = parser.parse_args()
    if options.split == "test" and not options.held_out:
        parser.error("the test split is held out: read evals/README.md, then add --held-out")
    if not os.environ.get("DATABASE_URL"):
        parser.error("DATABASE_URL is not set")

    questions = [q for q in load(HERE / "questions.jsonl") if q["split"] == options.split]
    path = HERE / "judgments.jsonl"
    asyncio.run(run(options, questions, load(path) if path.exists() else []))


if __name__ == "__main__":
    main()
