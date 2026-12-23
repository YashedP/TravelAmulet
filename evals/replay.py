"""Make 30 answers again from recordings, and fail when citations or refusals got worse.

    cd ai
    uv run python -I ../evals/replay.py                      # part of `make verify` and of CI
    uv run python -I ../evals/replay.py --pack DIR --places PLACES   # after a new recording

A recording holds what one answer read: the searches, the tools' answers, and the model's
replies. Everything else runs again, so a change to the graph, the citation check, or the
refusals shows here. No model is called and no network is used.

The recordings fit one wording of the prompts. After a change to a prompt, or to what is searched
for, record again: `make evals-record` (it needs a local model and a running service).
"""

import argparse
import asyncio
import json
import sys
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE / "tools")]
from travelamulet_ai.answers.graph import PROMPT_VERSION, Limits
from travelamulet_ai.llm import ModelSettings
from travelamulet_ai.regions import Regions
from travelamulet_ai.search.filters import GROUPS

import answers
from validate import load
from worlds import Recording, ReplayProvider, ReplayWorld, Row, read_places

FOLDER = HERE / "recordings"
THRESHOLDS = FOLDER / "thresholds.json"


async def replay(folder: Path = FOLDER) -> dict[str, dict[str, Any]]:
    regions = Regions(read_places(folder / "places.json"))
    records = {}
    for path in recordings(folder):
        recording = Recording.load(path)
        tracer_provider, spans = answers.tracing()
        deps = answers.build_deps(
            ReplayWorld(recording),
            ReplayProvider(recording),
            regions,
            ModelSettings(),
            tracer_provider,
            Limits(),
        )
        records[recording.id] = await answers.make_answer(deps, recording.question, spans)
    return records


def recordings(folder: Path) -> list[Path]:
    return sorted(
        p for p in folder.glob("*.json") if p.name not in ("places.json", "thresholds.json")
    )


def stale(folder: Path = FOLDER) -> list[str]:
    return [
        p.stem for p in recordings(folder) if Recording.load(p).prompt_version != PROMPT_VERSION
    ]


def summary(records: dict[str, dict], questions: list[dict]) -> dict[str, float | int]:
    """The numbers that the thresholds are about."""
    decline = {q["id"] for q in questions if q["expected_behaviour"] == "decline"}
    asked = [r for id_, r in records.items() if id_ not in decline]
    written = sum(r["claims_written"] for r in records.values())
    verified = sum(r["claims_verified"] for r in records.values())
    return {
        "questions": len(records),
        "errors": sum(r["ending"] == "error" for r in records.values()),
        "claims_verified_share": round(verified / written, 3) if written else 0.0,
        "declined_when_right": sum(
            records[i]["ending"] == "declined" for i in decline & set(records)
        ),
        "false_declines": sum(r["ending"] == "declined" for r in asked),
        "written_answers": sum(r["ending"] == "written" for r in asked),
        "false_quotes_shown": sum(false_quotes(r) for r in records.values()),
    }


def false_quotes(record: dict) -> int:
    """Cites on the page whose words are not at their offsets. There must never be one."""
    texts: dict[str, str] = {}
    wrong = 0
    for name, data in record["events"]:
        if name == "places":
            texts = {p["id"]: p["text"] for p in data["passages"]}
        elif name in ("lead", "claim") and (cite := data["cite"]):
            text = texts.get(cite["passage_id"], "")
            wrong += text[cite["start"] : cite["end"]] != cite["quote"] or not cite["quote"]
    return wrong


def failures(found: dict[str, float | int], thresholds: dict[str, dict[str, float]]) -> list[str]:
    problems = []
    for name, limit in thresholds.items():
        value = found[name]
        if "min" in limit and value < limit["min"]:
            problems.append(f"{name} is {value}, and has to be at least {limit['min']}")
        if "max" in limit and value > limit["max"]:
            problems.append(f"{name} is {value}, and may be at most {limit['max']}")
    return problems


def small_places(rows: list[Row], used: set[str]) -> list[Row]:
    """The wide regions, the towns with districts, and what the recordings name."""
    by_id = {row[0]: row for row in rows}
    parents = {row[3] for row in rows if row[3]}
    grouped = {title for titles in GROUPS.values() for title in titles}
    keep = {
        row[0]
        for row in rows
        if row[2] in ("continent", "country")
        or (row[2] in ("region", "city") and row[0] in parents)
        or row[1] in grouped
        or row[0] in used
    }
    for id_ in list(keep):
        at = by_id[id_][3]
        while at and at in by_id and at not in keep:
            keep.add(at)
            at = by_id[at][3]
    return [row for row in rows if row[0] in keep]


def pack(source: Path, places: Path) -> None:
    """Copy the chosen recordings here, with a small list of places."""
    ids = json.loads(THRESHOLDS.read_text(encoding="utf-8"))["ids"]
    used: set[str] = set()
    for id_ in ids:
        recording = Recording.load(source / f"{id_}.json")
        for found in recording.searches.values():
            used |= {place["id"] for place in found["places"]}
        recording.save(FOLDER / f"{id_}.json")
    rows = small_places(read_places(places), used)
    text = ",\n".join(json.dumps(row, ensure_ascii=False) for row in rows)
    (FOLDER / "places.json").write_text(f"[\n{text}\n]\n", encoding="utf-8")
    print(f"{len(ids)} recordings and {len(rows)} places")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pack", type=Path, help="folder that answers.py --record wrote")
    parser.add_argument("--places", type=Path, help="with --pack: all places")
    options = parser.parse_args()
    if options.pack:
        pack(options.pack, options.places)
        return 0
    if old := stale():
        print(f"a prompt changed after {len(old)} recordings: run `make evals-record`")
        return 1
    settings = json.loads(THRESHOLDS.read_text(encoding="utf-8"))
    records = asyncio.run(replay())
    found = summary(records, load(HERE / "questions.jsonl"))
    print(json.dumps(found, indent=1))
    problems = failures(found, settings["thresholds"])
    if set(records) != set(settings["ids"]):
        problems.append("the recordings are not the questions listed in thresholds.json")
    for problem in problems:
        print(f"FAILED: {problem}")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
