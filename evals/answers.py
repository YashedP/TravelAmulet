"""Make written answers for the questions, and score them.

    cd ai
    kubectl -n travelamulet port-forward svc/ai 18000:8000      # searches and tools
    export ANSWER_MODEL_PROVIDER=local ANSWER_MODEL=qwen3.5:4b ANSWER_REASONING_EFFORT=none
    uv run python -I ../evals/answers.py --places PLACES --url http://localhost:18000 --out DIR
    uv run python -I ../evals/answers.py --places PLACES --report DIR
    uv run python -I ../evals/answers.py --places PLACES --again DIR   # recordings, today's code

PLACES is a SQLite file with the table `places`, or a JSON list of rows. The run stops and
continues: a question with a line in DIR/results.jsonl is not asked again. With the provider
`none` it scores the search-only answers. With `openai` it needs --spend-money.
Only the development questions: the held-out ones belong to launch.py, which asks them once.

The numbers of a local model say whether the code works. They say nothing about the product.
"""

import argparse
import asyncio
import json
import os
import statistics
import sys
import time
from collections import Counter
from collections.abc import Iterable
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE / "tools")]
from opentelemetry.sdk.metrics import MeterProvider
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from travelamulet_ai.answers.evidence import MAX_PLACES
from travelamulet_ai.answers.graph import PROMPT_VERSION, Defences, Deps, Limits, answer
from travelamulet_ai.answers.observe import AnswerObserver
from travelamulet_ai.answers.reading import QuestionRead, Reading, finish_reading, read_with_rules
from travelamulet_ai.llm import ModelClient, ModelSettings
from travelamulet_ai.llm.budget import Budget
from travelamulet_ai.llm.provider import Provider
from travelamulet_ai.regions import Regions, expand

import metrics
import moves
from validate import load
from worlds import (
    HttpWorld,
    Recording,
    RecordingProvider,
    RecordingWorld,
    ReplayProvider,
    ReplayWorld,
    StaleRecordingError,
    read_places,
)

INDEX_UNKNOWN = 1


def build_deps(
    world: Any,
    provider: Provider | None,
    regions: Regions,
    settings: ModelSettings,
    tracer_provider: TracerProvider,
    limits: Limits,
    defences: Defences | None = None,
    budget: Budget | None = None,
) -> Deps:
    """The same steps as the service, with the outside replaced."""
    meters = MeterProvider()

    async def all_regions() -> Regions:
        return regions

    async def index_version() -> int:
        return INDEX_UNKNOWN

    budget = budget or Budget(None, settings.daily_answers, settings.daily_cost_usd)
    return Deps(
        search=world,
        tools=world,
        model=ModelClient(provider, settings, budget, tracer_provider, meters),
        model_name=provider.model if provider else None,
        regions=all_regions,
        index_version=index_version,
        observe=AnswerObserver(tracer_provider, meters),
        limits=limits,
        defences=defences or Defences(),
    )


def tracing() -> tuple[TracerProvider, InMemorySpanExporter]:
    spans = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(spans))
    return provider, spans


def model_failures(spans: InMemorySpanExporter) -> list[str]:
    """Why model calls gave no reply, such as "rejected: 404 model_not_found"."""
    failed = []
    for span in spans.get_finished_spans():
        found = span.attributes or {}
        reason = found.get("error.type")
        if found.get("travelamulet.outcome") == "cancelled":
            reason = "timeout"  # The time for the whole answer was up before that of the call.
        if span.name.startswith("chat ") and reason:
            detail = span.status.description or ""
            failed.append(f"{reason}: {detail}" if detail not in ("", reason) else str(reason))
    return failed


def spent(spans: InMemorySpanExporter) -> dict[str, float]:
    """Tokens and dollars of every model call."""
    found = [span.attributes or {} for span in spans.get_finished_spans()]
    return {
        "tokens_in": sum(f.get("gen_ai.usage.input_tokens", 0) for f in found),
        "tokens_cached": sum(f.get("gen_ai.usage.cache_read.input_tokens", 0) for f in found),
        "tokens_out": sum(f.get("gen_ai.usage.output_tokens", 0) for f in found),
        "tokens_reasoning": sum(f.get("gen_ai.usage.reasoning.output_tokens", 0) for f in found),
        "cost_usd": sum(f.get("travelamulet.model.cost_usd", 0.0) for f in found),
    }


async def make_answer(deps: Deps, question: str, spans: InMemorySpanExporter) -> dict[str, Any]:
    """The events of one answer and what its trace says, as one record."""
    spans.clear()
    started = time.perf_counter()
    events, times = [], {}
    async for event in answer(deps, question):
        events.append(event)
        times.setdefault(event.name, round(time.perf_counter() - started, 3))
    by_name = {event.name: event.data for event in events}
    last = events[-1]
    record: dict[str, Any] = {
        "ending": "error",
        "decline_reason": None,
        "events": [[event.name, event.data] for event in events],
        "seconds": round(time.perf_counter() - started, 3),
        "seconds_to": times,
        "steps": {},
        **spent(spans),
        "claims_written": 0,
        "claims_verified": 0,
        "claims_dropped": {},
        "model_failures": model_failures(spans),
    }
    if last.name == "done":
        mode = by_name.get("mode", by_name["start"])["mode"]
        declined = last.data["outcome"] == "no_information"
        record["decline_reason"] = last.data["decline_reason"]
        record["ending"] = "declined" if declined else mode
        if record["decline_reason"] == "not_supported":
            # The places are still shown, so it is neither a refusal nor a written answer.
            record["ending"] = "unsupported"
    record["places"] = [p["place_id"] for p in by_name.get("places", {}).get("places", [])]
    for span in spans.get_finished_spans():
        found = span.attributes or {}
        if span.name.startswith("answer ") and span.end_time and span.start_time:
            seconds = (span.end_time - span.start_time) / 1e9
            record["steps"][span.name.removeprefix("answer ")] = round(seconds, 3)
        if span.name == "answer write":
            record["claims_written"] = found.get("travelamulet.claims.written", 0)
            record["claims_verified"] = found.get("travelamulet.claims.verified", 0)
            prefix = "travelamulet.claims.dropped."
            record["claims_dropped"] = {
                k.removeprefix(prefix): v for k, v in found.items() if k.startswith(prefix)
            }
    return record


# --- Scoring the reader --------------------------------------------------------------------------

FIELDS = ("month", "region_in", "region_not_in", "budget", "budget_level", "trip_days", "traveller")


def parsed(reading: Reading) -> dict[str, Any]:
    """A reading in the form of the labels."""
    budget = None
    if reading.budget_amount:
        budget = [reading.budget_amount, reading.budget_period]
    return {
        "month": sorted(reading.months),
        "region_in": sorted(expand(reading.region_in)),
        "region_not_in": sorted(expand(reading.region_not_in)),
        "budget": budget,
        "budget_level": reading.budget_level,
        "trip_days": reading.trip_days,
        "traveller": reading.traveller,
    }


def labelled(constraints: dict[str, Any]) -> dict[str, Any]:
    amount = constraints.get("max_budget_usd")
    return {
        "month": sorted(constraints.get("month", [])),
        "region_in": sorted(expand(constraints.get("region_in", []))),
        "region_not_in": sorted(expand(constraints.get("region_not_in", []))),
        "budget": [amount, constraints.get("budget_period")] if amount else None,
        "budget_level": constraints.get("budget_level"),
        "trip_days": constraints.get("trip_days"),
        "traveller": constraints.get("traveller"),
    }


def survivors(reading: Reading, titles: Iterable[str], parents: dict[str, str | None]) -> list[str]:
    """The labelled places that the regions of a reading leave in."""
    inside, outside = set(expand(reading.region_in)), set(expand(reading.region_not_in))
    kept = []
    for title in titles:
        above: set[str] = set()
        at: str | None = title
        while at and at not in above:
            above.add(at)
            at = parents.get(at)
        if (not inside or above & inside) and not above & outside:
            kept.append(title)
    return kept


def score_reader(
    readings: dict[str, Reading], questions: list[dict], parents: dict[str, str | None]
) -> dict[str, Any]:
    """How often each field equals its label, and how many good places the regions let through."""
    right: Counter[str] = Counter()
    stated: Counter[str] = Counter()
    found: Counter[str] = Counter()
    kept = total = harmed = 0
    for question in questions:
        reading = readings[question["id"]]
        got, want = parsed(reading), labelled(question["constraints"])
        for name in FIELDS:
            right[name] += got[name] == want[name]
            if want[name]:
                stated[name] += 1
                found[name] += got[name] == want[name]
        titles = [label["title"] for label in question["expected"]]
        left = survivors(reading, titles, parents)
        kept += len(left)
        total += len(titles)
        harmed += bool(titles) and not left
    return {
        "questions": len(questions),
        "equal": {name: round(right[name] / len(questions), 3) for name in FIELDS},
        "stated": {name: f"{found[name]} of {stated[name]}" for name in FIELDS},
        "good_places_inside_the_regions": f"{kept} of {total}",
        "questions_with_no_good_place_left": harmed,
    }


# --- The report ----------------------------------------------------------------------------------


def grade(record: dict, question: dict, labels: dict[str, int], titles: dict[str, str]) -> dict:
    """What a record says next to the labels."""
    shown = [titles.get(id_, id_) for id_ in record["places"]]
    good = {title for title, value in labels.items() if value > 0}
    cited = {data["place_id"] for name, data in record["events"] if name == "claim"}
    if record["ending"] != "written":
        cited = set()
    return {
        "id": question["id"],
        "kind": question["kind"],
        "ending": record["ending"],
        "reason": record["decline_reason"],
        "should_decline": question["expected_behaviour"] == "decline",
        "good_shown": bool(good & set(shown)),
        "good_share": len(good & set(shown)) / len(shown) if shown else None,
        "good_cited": bool(good & {titles.get(id_, id_) for id_ in cited}),
        "places_cited": len(cited),
    }


def labels_of(questions: list[dict], judgments: list[dict]) -> dict[str, dict[str, int]]:
    """Grades by question and title. A judgment never replaces an original label."""
    labels = {q["id"]: {e["title"]: e["grade"] for e in q["expected"]} for q in questions}
    for judgment in judgments:
        if judgment["id"] in labels:
            labels[judgment["id"]].setdefault(judgment["title"], judgment["grade"])
    return labels


def report(records: dict[str, dict], questions: list[dict], labels: dict, titles: dict) -> dict:
    rows = [
        grade(records[q["id"]], q, labels[q["id"]], titles) for q in questions if q["id"] in records
    ]
    made = [records[row["id"]] for row in rows]
    answerable = [row for row in rows if not row["should_decline"]]
    unanswerable = [row for row in rows if row["should_decline"]]
    declined = [row for row in rows if row["ending"] == "declined"]
    right = [row for row in declined if row["should_decline"]]
    written = sum(r["claims_written"] for r in made)
    verified = sum(r["claims_verified"] for r in made)
    dropped: Counter[str] = Counter()
    for record in made:
        dropped.update(record["claims_dropped"])
    steps = {name: [r["steps"][name] for r in made if name in r["steps"]] for name in STEPS}
    share = [row["good_share"] for row in answerable if row["good_share"] is not None]
    return {
        "questions": len(rows),
        "answerable": len(answerable),
        "unanswerable": len(unanswerable),
        "endings_answerable": dict(Counter(row["ending"] for row in answerable)),
        "endings_unanswerable": dict(Counter(row["ending"] for row in unanswerable)),
        "good_place_shown": _part(sum(r["good_shown"] for r in answerable), len(answerable)),
        "good_share_of_places_shown": round(metrics.mean(share), 3) if share else None,
        "good_place_cited": _part(sum(r["good_cited"] for r in answerable), len(answerable)),
        "claims_verified": _part(verified, written),
        "claims_dropped": dict(dropped.most_common()),
        "decline_precision": _part(len(right), len(declined)),
        "decline_recall": _part(len(right), len(unanswerable)),
        "false_declines": [f"{r['id']} {r['reason']}" for r in declined if not r["should_decline"]],
        "missed_declines": [r["id"] for r in unanswerable if r["ending"] != "declined"],
        "errors": [row["id"] for row in rows if row["ending"] == "error"],
        "seconds": _times([r["seconds"] for r in made]),
        "seconds_to_places": _times(
            [r["seconds_to"]["places"] for r in made if "places" in r["seconds_to"]]
        ),
        "seconds_by_step": {name: _times(values) for name, values in steps.items() if values},
        "tokens_in_median": statistics.median(r["tokens_in"] for r in made) if made else 0,
        "tokens_out_median": statistics.median(r["tokens_out"] for r in made) if made else 0,
        "cost_usd": round(sum(r["cost_usd"] for r in made), 4),
    }


STEPS = ("read", "search", "check", "select", "gather", "publish", "write", "finish")


def _part(some: int, whole: int) -> str:
    return f"{some} of {whole}" + (f" ({some / whole:.0%})" if whole else "")


def _times(values: list[float]) -> dict[str, float]:
    if not values:
        return {}
    ordered = sorted(values)
    return {
        "median": round(statistics.median(ordered), 2),
        "p95": round(ordered[min(len(ordered) - 1, int(len(ordered) * 0.95))], 2),
    }


# --- The command ---------------------------------------------------------------------------------


def read_records(folder: Path) -> dict[str, dict]:
    path = folder / "results.jsonl"
    if not path.exists():
        return {}
    lines = path.read_text(encoding="utf-8").splitlines()
    return {record["id"]: record for record in map(json.loads, lines)}


async def ask(
    question: dict,
    world: Any,
    provider: Provider | None,
    regions: Regions,
    settings: ModelSettings,
    limits: Limits,
    budget: Budget | None = None,
) -> tuple[dict[str, Any], Recording]:
    """Make one answer, and keep everything that it read."""
    tracer_provider, spans = tracing()
    recording = Recording(
        question["id"], question["question"], PROMPT_VERSION, provider.model if provider else ""
    )
    deps = build_deps(
        RecordingWorld(world, recording),
        RecordingProvider(provider, recording) if provider else None,
        regions,
        settings,
        tracer_provider,
        limits,
        budget=budget,
    )
    record = {"id": question["id"]} | await make_answer(deps, question["question"], spans)
    return record, recording


def save_record(folder: Path, record: dict[str, Any]) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    with (folder / "results.jsonl").open("a", encoding="utf-8") as file:
        file.write(json.dumps(record, ensure_ascii=False) + "\n")


async def run(options: argparse.Namespace, questions: list[dict], regions: Regions) -> None:
    settings = ModelSettings()
    if settings.provider == "openai" and not options.spend_money:
        sys.exit("The provider openai costs money. Add --spend-money.")
    provider: Provider | None = None
    if settings.provider != "none":
        from travelamulet_ai.llm.responses import ResponsesProvider

        provider = ResponsesProvider(settings)
    options.out.mkdir(parents=True, exist_ok=True)
    done = read_records(options.out)
    world = HttpWorld(options.url)
    limits = Limits(total=options.seconds, search=30, tools=30)
    for number, question in enumerate(questions, 1):
        if question["id"] in done:
            continue
        spent = sum(record["cost_usd"] for record in read_records(options.out).values())
        if spent >= options.max_usd:
            sys.exit(f"Stopped after ${spent:.2f}. Raise --max-usd to go on.")
        record, recording = await ask(question, world, provider, regions, settings, limits)
        if options.record:
            options.record.mkdir(parents=True, exist_ok=True)
            recording.save(options.record / f"{question['id']}.json")
        save_record(options.out, record)
        verified = f"{record['claims_verified']}/{record['claims_written']}"
        print(
            f"{number}/{len(questions)} {question['id']} {record['ending']} "
            f"{record['decline_reason'] or ''} claims {verified} {record['seconds']:.0f} s",
            flush=True,
        )
        if options.pause:
            await asyncio.sleep(options.pause)
    if provider:
        await provider.close()


async def again(folder: Path, questions: list[dict], regions: Regions) -> dict[str, dict]:
    """The recorded answers made anew: what today's checks do with the same model replies.

    Times stay those of the real run. A question whose searches changed keeps its old answer.
    """
    records = read_records(folder)
    for question in questions:
        path = folder / "rec" / f"{question['id']}.json"
        if not path.exists():
            continue
        recording = Recording.load(path)
        tracer_provider, spans = tracing()
        provider = ReplayProvider(recording) if recording.replies else None
        deps = build_deps(
            ReplayWorld(recording), provider, regions, ModelSettings(), tracer_provider, Limits()
        )
        try:
            new = await make_answer(deps, question["question"], spans)
        except StaleRecordingError as error:
            print(f"not made anew: {error}")
            continue
        old = records.get(question["id"], {})
        times = {name: old[name] for name in ("seconds", "seconds_to", "steps") if name in old}
        records[question["id"]] = {"id": question["id"]} | new | times
    return records


def readings_of(records: Path, questions: list[dict], regions: Regions) -> dict[str, Reading]:
    """What the model read, from the recordings, checked by the code of today."""
    found = {}
    for question in questions:
        path = records / f"{question['id']}.json"
        if path.exists() and (replies := Recording.load(path).replies):
            try:
                read = QuestionRead.model_validate_json(replies[0]["text"])
            except ValueError:
                continue
            found[question["id"]] = finish_reading(question["question"], read, regions)
    return found


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--places", type=Path, required=True, help="SQLite or JSON with all places")
    parser.add_argument("--url", help="a running AI service, for searches and tools")
    parser.add_argument("--out", type=Path, help="folder for results.jsonl")
    parser.add_argument("--record", type=Path, help="folder for recordings, to replay an answer")
    parser.add_argument("--report", type=Path, help="score a folder and stop")
    parser.add_argument("--again", type=Path, help="like --report, from the recordings in it")
    parser.add_argument("--reader", action="store_true", help="score the reader without a model")
    parser.add_argument("--ids", nargs="*", help="only these questions")
    parser.add_argument("--chosen", action="store_true", help="only the 30 questions of CI")
    parser.add_argument("--seconds", type=float, default=75, help="for one answer")
    parser.add_argument("--pause", type=float, default=0, help="seconds between questions")
    parser.add_argument("--spend-money", action="store_true")
    parser.add_argument("--max-usd", type=float, default=1, help="stop when a folder cost this")
    options = parser.parse_args()

    questions = [q for q in load(HERE / "questions.jsonl") if q["split"] == "dev"]
    if options.chosen:
        chosen = json.loads((HERE / "recordings" / "thresholds.json").read_text(encoding="utf-8"))
        options.ids = chosen["ids"]
    if options.ids:
        questions = [q for q in questions if q["id"] in options.ids]
    rows = read_places(options.places)
    regions = Regions(rows)
    titles = {row[0]: row[1] for row in rows}
    parents = {row[1]: titles.get(row[3] or "") for row in rows}
    questions, judgments = moves.follow(questions, load(HERE / "judgments.jsonl"), parents)
    if missing := moves.missing(questions, judgments, parents):
        parser.error(
            f"labelled places that are not in {options.places}: {missing}. "
            "`python -I ../evals/moves.py --write` looks for their new titles"
        )

    if options.reader:
        readings = {q["id"]: read_with_rules(q["question"], regions) for q in questions}
        print(json.dumps({"rules": score_reader(readings, questions, parents)}, indent=1))
        return
    if not options.report and not options.again:
        if not options.url or not options.out:
            parser.error("--url and --out are required to make answers")
        asyncio.run(run(options, questions, regions))
    folder = options.report or options.again or options.out
    if options.again:
        records = asyncio.run(again(folder, questions, regions))
        lines = [json.dumps(record, ensure_ascii=False) + "\n" for record in records.values()]
        (folder / "again.jsonl").write_text("".join(lines), encoding="utf-8")
    else:
        records = read_records(folder)
    labels = labels_of(questions, judgments)
    summary: dict[str, Any] = {
        "model": os.environ.get("ANSWER_MODEL", ""),
        "places_at_most": MAX_PLACES,
        "answers": report(records, questions, labels, titles),
    }
    recorded = options.record or folder / "rec"
    if recorded.exists():
        readings = readings_of(recorded, questions, regions)
        asked = [q for q in questions if q["id"] in readings]
        if asked:
            summary["reader"] = score_reader(readings, asked, parents)
    (folder / "summary.json").write_text(json.dumps(summary, indent=1) + "\n", encoding="utf-8")
    print(json.dumps(summary, indent=1))


if __name__ == "__main__":
    main()
