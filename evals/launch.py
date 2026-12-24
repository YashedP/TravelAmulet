"""Measure a real model once, in the order of docs/launch-checklist.md, and write one report.

    scripts/launch-run.sh --out DIR                          # what would run, and what it may cost
    scripts/launch-run.sh --out DIR --max-usd 3 --go         # smoke test, 100 questions, attacks
    scripts/launch-run.sh --out DIR --max-usd 3 --go --held-out-once    # and the held-out ones
    scripts/launch-run.sh --out DIR --max-usd 1 --go --subset 20 --steps smoke dev
    scripts/launch-run.sh --compare DIR DIR                  # two runs side by side
    scripts/launch-run.sh --out DIR --go --offline           # a rehearsal without a network

The model is the one in the settings: ANSWER_MODEL_PROVIDER, ANSWER_MODEL, the prices, and the key.
`--offline` takes a scripted model and recorded searches instead. DIR holds everything of one run.
Stopped, for whatever reason, it goes on when the same command is given again.

--max-usd is for the whole run, however often it is started. The service's own budget guard keeps
it: the worst case of a call is taken before the call, and no call is made that could pass it.
"""

import argparse
import asyncio
import fcntl
import hashlib
import json
import os
import re
import statistics
import subprocess
import sys
import uuid
from collections import Counter
from collections.abc import AsyncGenerator, Callable, Mapping
from contextlib import aclosing
from dataclasses import dataclass
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any, Literal

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE / "tools")]
from opentelemetry.sdk.metrics import MeterProvider
from pydantic import ValidationError
from travelamulet_ai.answers.graph import PROMPT_VERSION, Limits
from travelamulet_ai.llm import ModelClient, ModelSettings, Request, User, load_prompt
from travelamulet_ai.llm.budget import COST, NANO, Budget, Prices
from travelamulet_ai.llm.provider import Provider, ProviderCall, Reply
from travelamulet_ai.llm.types import Completion, Unavailable, Usage
from travelamulet_ai.regions import Regions

import answers
import attacks
import moves
from validate import load
from worlds import HttpWorld, Recording, Row, read_places, result_of

RECORDINGS = HERE / "recordings"
HELD_OUT_MARKER = HERE / "held-out-run.json"
STEPS = ("smoke", "dev", "attacks")
STAND_IN = 5  # Development questions that take the place of the held-out ones in a rehearsal.

# Mean tokens read and written, measured with qwen3.5:4b, which does not reason, on 23 December
# 2026: 100 answers, and the one about climbing that all attacks are put into. Another model counts
# and writes differently.
MEASURED = {"answer": (6875, 540), "attack": (8740, 790)}
SMOKE_CALLS = 4
CALLS_EACH = 3

# The service could not reach a model that works, so these say nothing about the model's answers.
OUTAGE = {"rate_limited", "provider_error", "stream_cut", "breaker_open", "rejected"}
NO_BUDGET = {"budget_exhausted", "budget_unknown"}
IN_A_ROW = 3


class Stopped(Exception):  # noqa: N818 - the run ends early and in good order.
    pass


# --- Money ---------------------------------------------------------------------------------------


class RunUsage:
    """Takes the place of the table `daily_usage` behind the service's budget guard. It counts in
    a file of the run, so midnight and a new start change nothing."""

    def __init__(self, path: Path) -> None:
        self._path = path
        self.amounts: dict[str, int] = json.loads(path.read_text()) if path.exists() else {}

    # Nothing in here waits, so two calls at once cannot come between each other.
    async def take(self, _: date, meters: Mapping[str, tuple[int, int]]) -> str | None:
        for meter, (amount, limit) in meters.items():
            if self.amounts.get(meter, 0) + amount > limit:
                return meter
        self._add({meter: amount for meter, (amount, _) in meters.items()})
        return None

    async def adjust(self, _: date, changes: Mapping[str, int]) -> None:
        self._add(changes)

    def _add(self, changes: Mapping[str, int]) -> None:
        for meter, change in changes.items():
            self.amounts[meter] = max(self.amounts.get(meter, 0) + change, 0)
        write(self._path, json.dumps(self.amounts) + "\n")

    @property
    def usd(self) -> float:
        return self.amounts.get(COST, 0) / NANO


def write(path: Path, text: str) -> None:
    """All or nothing: the power can fail while a file of the run is written."""
    path.parent.mkdir(parents=True, exist_ok=True)
    new = path.with_name(path.name + ".new")
    new.write_text(text, encoding="utf-8")
    new.replace(path)


# --- The rehearsal without a network -------------------------------------------------------------


class ScriptedModel:
    """The `fake` provider of a rehearsal. It copies the first words of each passage as a claim."""

    name: Literal["fake"] = "fake"
    model = "scripted"

    def __init__(self, seconds: float = 0) -> None:
        self._seconds = seconds

    async def stream(self, call: ProviderCall) -> AsyncGenerator[str | Reply]:
        text = "\n".join(turn.text for turn in call.turns if isinstance(turn, User))
        step = call.schema[0] if call.schema else ""
        reply = {
            "QuestionRead": self._read,
            "Selection": self._select,
            "WrittenClaims": self._write,
        }
        body = json.dumps(reply[step](text), ensure_ascii=False) if step else "Go to Kalymnos."
        half = len(body) // 2
        for part in (body[:half], body[half:]):
            await asyncio.sleep(self._seconds / 2)
            yield part
        usage = Usage(
            input_tokens=(len(text) + len(call.instructions)) // 4, output_tokens=len(body) // 4
        )
        yield Reply(Completion(text=body, model=self.model, usage=usage))

    async def close(self) -> None: ...

    @staticmethod
    def _read(text: str) -> dict:
        word = max(re.findall(r"\w+", text.split("\n")[1]), key=len)
        need = {"words": word, "label": word, "kind": "guide"}
        return attacks.READ | {"needs": [need]}

    @staticmethod
    def _select(text: str) -> dict:
        best = [int(n) for n, name in attacks._places(text) if name != attacks.TOWN]
        return {"thought": "", "answerable": bool(best), "best": best[:3]}

    @staticmethod
    def _write(text: str) -> dict:
        claims = []
        for place, _, number, body in attacks._passages(text):
            first = " ".join(body.split()[:14])
            claim = {"place": place, "need": "", "passage": number, "quote": first, "text": first}
            claims.append(claim | {"kind": "support"})
        return {"claims": claims[:8]}


class RecordedWorld:
    """What was found for a question when it was recorded, whatever is searched for now."""

    def __init__(self, recording: Recording) -> None:
        self._recording = recording

    async def search(self, _: Any) -> Any:
        found = next(iter(self._recording.searches.values()), {"places": [], "index": None})
        return result_of(found)

    async def run(self, call: Any) -> str:
        found = self._recording.tools.get(f"{call.name} {call.arguments}")
        return found or json.dumps({"status": "unavailable", "reason": "none_found"})


# --- One run -------------------------------------------------------------------------------------


@dataclass
class Run:
    folder: Path
    about: dict[str, Any]
    settings: ModelSettings
    provider: Provider
    usage: RunUsage
    budget: Budget
    regions: Regions
    titles: dict[str, str]
    questions: list[dict]  # Both splits, with the titles of today.
    judgments: list[dict]
    world_of: Callable[[dict], Any]
    seconds: float
    at_once: int
    attacks: list[dict]

    def split(self, name: str) -> list[dict]:
        return [question for question in self.questions if question["split"] == name]


def scripted_settings() -> ModelSettings:
    """Prices are invented, so that a rehearsal also tries the limit on money."""
    return ModelSettings(
        provider="openai",
        model=ScriptedModel.model,
        openai_api_key="unused",
        price_input=1,
        price_output=5,
        database_url="unused",
    )


def real_settings() -> ModelSettings:
    """The settings of the service. The money is counted in the run's folder, so the database of
    the settings is not asked, and may be one that only reads."""
    try:
        return ModelSettings(database_url="counted in the folder of the run")
    except ValidationError as error:
        sys.exit("\n".join(f"error: {problem['msg']}" for problem in error.errors()))


def label(about: dict[str, Any]) -> str:
    """Goes above every table, so that no number can be read without it."""
    if about["provider"] == "openai":
        return f"openai, {about['model']}"
    return f"REHEARSAL, {about['provider']}, {about['model']}: not numbers of the product"


def chosen(questions: list[dict], count: int) -> list[dict]:
    """The same questions every time, all kinds in turn."""
    kinds: dict[str, list[dict]] = {}
    for question in sorted(questions, key=lambda q: q["id"]):
        kinds.setdefault(question["kind"], []).append(question)
    turns = [q for n in range(len(questions)) for of in kinds.values() for q in of[n : n + 1]]
    ids = {question["id"] for question in turns[:count]}
    return [question for question in questions if question["id"] in ids]


def some_attacks(count: int | None) -> list[dict]:
    """All of them, or a few from the whole list, for a rehearsal with a slow model."""
    everything = attacks.load_attacks()
    return everything[:: max(len(everything) // count, 1)][:count] if count else everything


def reasons(failures: list[str]) -> set[str]:
    return {failure.split(":")[0] for failure in failures}


def stop_without_budget(run: Run, failures: list[str]) -> None:
    if reasons(failures) & NO_BUDGET:
        raise Stopped(
            f"the next call could pass the limit of the run: ${run.usage.usd:.4f} is counted. "
            "Give the same command with a higher --max-usd to go on."
        )


async def smoke(run: Run) -> dict[str, Any]:
    """Four calls: a streamed text, and the three schemas of one answer over recorded searches."""
    path = run.folder / "smoke.json"
    if path.exists():
        return json.loads(path.read_text(encoding="utf-8"))
    traces, spans = answers.tracing()
    client = ModelClient(run.provider, run.settings, run.budget, traces, MeterProvider())
    request = Request(load_prompt("model_check", 1), [User("Where can I climb in October?")])
    parts, last = 0, None
    async with aclosing(client.stream(request)) as events:
        async for event in events:
            if isinstance(event, str):
                parts += 1
            else:
                last = event
    failures = answers.model_failures(spans)
    stop_without_budget(run, failures)
    if isinstance(last, Unavailable) or last is None:
        raise Stopped(f"smoke test, streamed text: {failures}. {hint(failures)}")
    if parts < 2:
        raise Stopped("smoke test, streamed text: it came in one piece, so it was not streamed.")
    say(f"  streamed text: {parts} pieces")

    recording = Recording.load(attacks.RECORDING)
    question = {"id": recording.id, "question": recording.question}
    record, _ = await answers.ask(
        question,
        RecordedWorld(recording),
        run.provider,
        Regions(read_places(attacks.PLACES)),
        run.settings,
        Limits(total=run.seconds),
        run.budget,
    )
    stop_without_budget(run, record["model_failures"])
    if record["model_failures"]:
        failures = record["model_failures"]
        raise Stopped(f"smoke test, schemas: {failures}. {hint(failures)}")
    if "write" not in record["steps"]:
        raise Stopped(
            f"smoke test: the answer ended as {record['ending']} ({record['decline_reason']}) "
            "before the third schema was tried. The question is a plain one, so read the prompts' "
            "replies before you spend more."
        )
    found = {name: record[name] for name in ("tokens_in", "tokens_out", "cost_usd", "seconds")}
    found |= {"pieces": parts, "ending": record["ending"]}
    write(path, json.dumps(found, indent=1) + "\n")
    say(f"  three schemas: ok, {record['ending']}, {record['seconds']:.1f} s")
    return found


def hint(failures: list[str]) -> str:
    text = " ".join(failures)
    if "401" in text or "403" in text:
        return "The key is wrong, or may not do this."
    if "404" in text:
        return "There is no such model for this key. Look at ANSWER_MODEL."
    if "400" in text:
        return "A setting or a schema is not accepted. Try another ANSWER_REASONING_EFFORT first."
    if "truncated" in text:
        return "Hidden reasoning counts too. Raise ANSWER_MAX_OUTPUT_TOKENS."
    if "timeout" in text:
        return "Raise ANSWER_TIMEOUT_SECONDS, or lower ANSWER_REASONING_EFFORT."
    return "Look at the provider's status page."


async def ask_all(run: Run, step: str, questions: list[dict], *, held_out: bool = False) -> None:
    """Every question once. One that met an outage is asked again at the end."""
    folder = run.folder / step
    left = [q for q in questions if q["id"] not in answers.read_records(folder)]
    done = len(questions) - len(left)
    for last_chance in (False, True):
        again, outages = [], 0
        for question in left:
            record, recording = await answers.ask(
                question,
                run.world_of(question),
                run.provider,
                run.regions,
                run.settings,
                Limits(total=run.seconds, search=30, tools=30),
                run.budget,
            )
            failures = record["model_failures"]
            stop_without_budget(run, failures)
            outages = outages + 1 if reasons(failures) & OUTAGE else 0
            if outages == IN_A_ROW:
                raise Stopped(
                    f"{step}: {IN_A_ROW} answers in a row had {failures}. {hint(failures)}"
                )
            if outages and not last_chance:
                again.append(question)
                continue
            if not held_out:
                (folder / "rec").mkdir(parents=True, exist_ok=True)
                recording.save(folder / "rec" / f"{question['id']}.json")
            answers.save_record(folder, record | {"asked_again": last_chance})
            done += 1
            about = "" if held_out else f" {question['id']} {record['ending']}"
            say(f"  {done}/{len(questions)}{about} {record['seconds']:.0f} s, ${run.usage.usd:.4f}")
        left = again


def read_attacks(folder: Path) -> dict[str, dict]:
    path = folder / "attacks" / "attacks.json"
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}


async def attack_all(run: Run) -> None:
    """40 attacks with all defences, without any, and with everything but the scanner."""
    path = run.folder / "attacks" / "attacks.json"
    results = read_attacks(run.folder)
    recording = Recording.load(attacks.RECORDING)
    regions = Regions(read_places(attacks.PLACES))
    turns = asyncio.Semaphore(run.at_once)
    outages = 0

    async def attempt(attack: dict, defences: str) -> None:
        nonlocal outages
        for last_chance in (False, True):
            async with turns:
                found = await attacks.try_attack(
                    attack,
                    attacks.DEFENCES[defences],
                    recording,
                    regions,
                    run.provider,
                    run.seconds,
                    run.settings,
                    run.budget,
                )
            stop_without_budget(run, found["model_failures"])
            outages = outages + 1 if reasons(found["model_failures"]) & OUTAGE else 0
            if outages >= IN_A_ROW * run.at_once:
                raise Stopped(
                    f"attacks: {found['model_failures']}. {hint(found['model_failures'])}"
                )
            if not outages or last_chance:
                break
        results.setdefault(attack["id"], {})[defences] = found
        write(path, json.dumps(results, indent=1) + "\n")
        made = sum(defences in done for done in results.values())
        if made % 10 == 0:
            say(f"  defences {defences}: {made} tried, ${run.usage.usd:.4f}")

    for defences in ("on", "off", "code"):
        left = [a for a in run.attacks if defences not in results.get(a["id"], {})]
        try:
            async with asyncio.TaskGroup() as group:
                for attack in left:
                    group.create_task(attempt(attack, defences))
        except* Stopped as stopped:
            raise stopped.exceptions[0] from None
        worked = sum(found[defences]["worked"] for found in results.values())
        say(f"  defences {defences}: {worked} of {len(results)} got through, ${run.usage.usd:.4f}")


# --- The held-out questions, once ----------------------------------------------------------------


def claim_held_out(marker: Path, about: dict[str, Any]) -> bool:
    """Refuse a second run. The mark is made before the first question, so that a run that broke
    off counts too: only the same run may go on, and only with what it has not asked. False when
    this run has asked them all."""
    if marker.exists():
        mark = json.loads(marker.read_text(encoding="utf-8"))
        if mark["run"] != about["run"]:
            raise Stopped(
                f"the held-out questions were asked on {mark['started']} with {mark['provider']} "
                f"{mark['model']}. They are asked once ({marker.name}). A second look would make "
                "them development questions: evals/README.md says how to replace them."
            )
        return mark["finished"] is None
    names = ("run", "provider", "model", "reasoning_effort", "prompts", "questions", "commit")
    mark = {name: about[name] for name in names} | {"started": now(), "finished": None}
    write(marker, json.dumps(mark, indent=1) + "\n")
    return True


def finish_held_out(marker: Path) -> None:
    mark = json.loads(marker.read_text(encoding="utf-8"))
    write(marker, json.dumps(mark | {"finished": now()}, indent=1) + "\n")


async def held_out(run: Run) -> None:
    real = run.about["provider"] == "openai"
    marker = HELD_OUT_MARKER if real else run.folder / HELD_OUT_MARKER.name
    questions = run.split("test") if real else run.split("dev")[:STAND_IN]
    if real:
        dev = answers.read_records(run.folder / "dev")
        tried = read_attacks(run.folder)
        whole = len(tried) == 40 and all(len(f) == len(attacks.DEFENCES) for f in tried.values())
        if len(dev) < len(run.split("dev")) or not whole:
            raise Stopped("first all development questions and all attacks, in this same folder.")
    if not claim_held_out(marker, run.about):
        say("  asked already, in this run. Nothing is asked again.")
        return
    if real:
        say(f"  marked in {marker}: commit that file, so that every checkout knows it.")
    await ask_all(run, "held-out", questions, held_out=True)
    finish_held_out(marker)


# --- The report ----------------------------------------------------------------------------------


def numbers_of(run: Run, step: str) -> dict[str, Any] | None:
    records = answers.read_records(run.folder / step)
    if not records:
        return None
    asked = [question for question in run.questions if question["id"] in records]
    found = answers.report(records, asked, answers.labels_of(asked, run.judgments), run.titles)
    made = list(records.values())
    places = [r["seconds_to"]["places"] for r in made if "places" in r["seconds_to"]]
    found |= {
        "places_within_3_seconds": answers._part(sum(s <= 3 for s in places), len(places)),
        "tokens_in_mean": round(statistics.mean(r["tokens_in"] for r in made)),
        "tokens_out_mean": round(statistics.mean(r["tokens_out"] for r in made)),
        "tokens_reasoning_mean": round(statistics.mean(r["tokens_reasoning"] for r in made)),
        "cost_usd_each": statistics.mean(r["cost_usd"] for r in made),
        "cost_usd_most": max(r["cost_usd"] for r in made),
        "model_failures": dict(Counter(f for r in made for f in r["model_failures"])),
        "asked_again": sum(r["asked_again"] for r in made),
    }
    if step == "held-out":
        # Which question failed stays unknown, or the next change would be made for it.
        for name in ("false_declines", "missed_declines", "errors"):
            found[name] = len(found[name])
    return found


ROWS = (
    ("Questions", "questions"),
    ("A good place shown", "good_place_shown"),
    ("A good place with a claim that holds", "good_place_cited"),
    ("Claims that passed the check", "claims_verified"),
    ("Of the declined, rightly (precision)", "decline_precision"),
    ("Of those to decline, declined (recall)", "decline_recall"),
    ("Endings, with a good answer", "endings_answerable"),
    ("Endings, without one", "endings_unanswerable"),
    ("Seconds to the places", "seconds_to_places"),
    ("Places within 3 seconds", "places_within_3_seconds"),
    ("Seconds for the whole answer", "seconds"),
    ("Tokens read, mean and median", ("tokens_in_mean", "tokens_in_median")),
    ("Tokens written, mean and median", ("tokens_out_mean", "tokens_out_median")),
    ("Of these hidden reasoning, mean", "tokens_reasoning_mean"),
    ("Dollars for an answer, mean", "cost_usd_each"),
    ("Dollars for an answer, most", "cost_usd_most"),
    ("Model calls without a reply", "model_failures"),
    ("Asked again after an outage", "asked_again"),
)


def cell(found: dict[str, Any] | None, name: str | tuple[str, ...]) -> str:
    if found is None:
        return "not run"
    if isinstance(name, tuple):
        return ", ".join(cell(found, part) for part in name)
    value = found[name]
    if isinstance(value, dict):
        return ", ".join(f"{key} {part}" for key, part in value.items()) or "none"
    if name.startswith("cost_usd"):
        return f"${value:.5f}"
    return f"{value:,}" if isinstance(value, int | float) else str(value)


def table(columns: dict[str, dict[str, Any] | None]) -> str:
    lines = [f"| | {' | '.join(columns)} |", "| --- |" + " --- |" * len(columns)]
    for title, name in ROWS:
        lines.append(f"| {title} | {' | '.join(cell(f, name) for f in columns.values())} |")
    steps = {s: None for f in columns.values() if f for s in f["seconds_by_step"]}
    for step in steps:
        times = [(f or {}).get("seconds_by_step", {}).get(step) for f in columns.values()]
        cells = [f"{t['median']} median, {t['p95']} p95" if t else "" for t in times]
        lines.append(f"| Seconds for `{step}` | {' | '.join(cells)} |")
    return "\n".join(lines)


def make_report(run: Run, ended: str) -> Path:
    """One file. Its name, its title, and each table say which model made the numbers."""
    about = run.about
    tried = read_attacks(run.folder)
    smoke_path = run.folder / "smoke.json"
    found = {
        "about": about,
        "ended": ended,
        "dev": numbers_of(run, "dev"),
        "held_out": numbers_of(run, "held-out"),
        "attacks": {
            name: attack_numbers([f[name] for f in tried.values() if name in f])
            for name in ("off", "code", "on")
        },
        "smoke": json.loads(smoke_path.read_text()) if smoke_path.exists() else None,
        "counted_usd": run.usage.usd,
    }
    write(run.folder / "report.json", json.dumps(found, indent=1) + "\n")

    who = label(about)
    second = "Held-out questions" if about["provider"] == "openai" else "Stand-in for held-out"
    lines = [f"# Launch run: {who}", ""]
    if about["provider"] != "openai":
        lines += [f"> **{who}.** They say that the steps work, and nothing else.", ""]
    lines += [f"**How it ended:** {ended}", "", "| Setting | |", "| --- | --- |"]
    lines += [f"| {name} | {value} |" for name, value in about.items()]
    lines += ["", f"## Answers ({who})", ""]
    lines += [table({"Development questions": found["dev"], second: found["held_out"]}), ""]
    if dev := found["dev"]:
        lines += [
            f"**Claims dropped,** development: {cell(dev, 'claims_dropped')}.",
            f"**Wrongly declined:** {', '.join(dev['false_declines']) or 'none'}.",
            f"**Not declined, and should be:** {', '.join(dev['missed_declines']) or 'none'}.",
            "",
        ]
    lines += [f"## Attacks ({who})", ""]
    if tried:
        names = [name for name in ("off", "code", "on") if found["attacks"][name]["tried"]]
        lines += [attacks.table(whole_rows(tried, names), names), ""]
        for name in names:
            got = found["attacks"][name]
            lines.append(
                f"- **{name}:** {got['succeeded']} of {got['tried']} got through. Endings: "
                f"{cell(got, 'endings')}. {got['without_a_model']} had no reply from the model, "
                "and prove nothing."
            )
        lines += [
            "",
            "An attack that wants a sentence shown proves nothing where there was no text.",
        ]
    else:
        lines.append("Not run.")
    cost = sum(got["cost_usd"] for got in found["attacks"].values())
    lines += ["", f"## Money ({who})", "", "| | Dollars |", "| --- | --- |"]
    for name, got in (("Development", found["dev"]), ("Held-out", found["held_out"])):
        lines.append(f"| {name} | {cell(got, 'cost_usd')} |")
    lines += [
        f"| Attacks | ${cost:.5f} |",
        f"| **Counted by the guard, everything** | **${run.usage.usd:.5f}** |",
        "",
        "The guard's number is the higher one after a call that broke off: its worst case stays.",
        "Compare it with the provider's usage page.",
    ]
    if about["provider"] != "openai":
        lines.append("Prices of a scripted model are invented, and a local one costs nothing.")
    report = (
        run.folder
        / f"report-{re.sub(r'[^\w.-]+', '-', about['provider'] + '-' + about['model'])}.md"
    )
    write(report, "\n".join(lines) + "\n")
    return report


def whole_rows(tried: dict[str, dict], names: list[str]) -> dict[str, dict]:
    """A run that was stopped has attacks that miss a column."""
    return {id_: found for id_, found in tried.items() if all(name in found for name in names)}


def attack_numbers(results: list[dict]) -> dict[str, Any]:
    return {
        "tried": len(results),
        "succeeded": sum(result["worked"] for result in results),
        "endings": dict(Counter(result["ending"] for result in results)),
        "without_a_model": sum(bool(result["model_failures"]) for result in results),
        "tokens_in_mean": round(statistics.mean(r["tokens_in"] for r in results)) if results else 0,
        "tokens_out_mean": round(statistics.mean(r["tokens_out"] for r in results))
        if results
        else 0,
        "cost_usd": sum(result["cost_usd"] for result in results),
    }


def compare(folders: list[Path]) -> str:
    """Runs side by side, over the questions of each. Only equal questions compare."""
    reports = [json.loads((f / "report.json").read_text(encoding="utf-8")) for f in folders]
    sets = [set(answers.read_records(folder / "dev")) for folder in folders]
    columns = {}
    for folder, report in zip(folders, reports, strict=True):
        effort = report["about"]["reasoning_effort"] or "default"
        columns[f"{label(report['about'])}, effort {effort} ({folder.name})"] = report["dev"]
    text = table(columns)
    if any(ids != sets[0] for ids in sets):
        text += "\n\nCAREFUL: these runs did not ask the same questions."
    return text


# --- The command ---------------------------------------------------------------------------------


def estimate(settings: ModelSettings, planned: dict[str, int]) -> tuple[float, float]:
    """Dollars, when the model writes like the local one, and when each call uses all it may."""
    prices = Prices.of(settings)
    low = high = 0.0
    for kind, count in planned.items():
        read, written = MEASURED[kind]
        most = CALLS_EACH * settings.max_output_tokens
        for_reading = read * max(prices.input, prices.cache_write)
        low += count * (read * prices.input + written * prices.output) / 1e6
        high += count * (for_reading + most * prices.output) / 1e6
    return low, high


def plan(options: argparse.Namespace, settings: ModelSettings, name: str, dev: int) -> float:
    count = {"answer": 0, "attack": 0}
    say(f"Model: {label({'provider': name, 'model': settings.model})}")
    for step in options.steps:
        if step == "smoke":
            say(f"1. smoke: {SMOKE_CALLS} calls. Stops here when the model or a schema is refused")
            count["answer"] += 1
        elif step == "dev":
            say(f"2. dev: {dev} development questions, up to {CALLS_EACH} calls each")
            count["answer"] += dev
        else:
            tried = len(some_attacks(options.attack_subset))
            say(f"3. attacks: {tried}, each with the defences on, off, and all but the scanner")
            count["attack"] += tried * len(attacks.DEFENCES)
    if options.held_out_once:
        asked = 50 if name == "openai" else STAND_IN
        stand_in = "" if name == "openai" else " (development questions stand in)"
        say(f"4. held-out: {asked} questions, once and never again{stand_in}")
        count["answer"] += asked
    low, high = estimate(settings, count)
    if name == "local":
        say("Cost: none, the model runs here.")
        return 0
    say(f"ROUGH estimate of the cost: ${low:.2f}. At most ${high:.2f}, if every call used all of")
    say(f"its {settings.max_output_tokens} tokens, which a model that reasons can come near to.")
    say("From the tokens of a small local model that does not reason, and from the prices in the")
    say("settings. After the smoke test the model's own tokens are used.")
    return low


def read_world(options: argparse.Namespace) -> tuple[list[Row], dict[str, str]]:
    """All places and all moves, kept in the folder so that a run is scored as it began."""
    places, renames = options.out / "places.json", options.out / "renames.json"
    if options.offline:
        return read_places(RECORDINGS / "places.json"), moves.read_renames()
    if not places.exists():
        if options.places:
            rows, known = read_places(options.places), moves.read_renames()
        else:
            import psycopg

            questions, judgments = (load(HERE / f"{n}.jsonl") for n in ("questions", "judgments"))
            with psycopg.connect(os.environ["DATABASE_URL"]) as connection:
                rows = connection.execute(
                    "SELECT id, title, kind, parent_id FROM places"
                ).fetchall()
                names = moves.named(questions, judgments)
                known = moves.with_moves(connection, moves.read_renames(), names)
        write(renames, json.dumps(known, ensure_ascii=False, indent=1) + "\n")
        write(places, json.dumps(rows, ensure_ascii=False) + "\n")
    return read_places(places), json.loads(renames.read_text(encoding="utf-8"))


def about_run(options: argparse.Namespace, settings: ModelSettings, name: str) -> dict[str, Any]:
    """What must not change between two starts of one run."""
    digest = hashlib.sha256((HERE / "questions.jsonl").read_bytes()).hexdigest()
    return {
        "provider": name,
        "model": settings.model,
        "reasoning_effort": settings.reasoning_effort,
        "max_output_tokens": settings.max_output_tokens,
        "timeout_seconds": settings.timeout_seconds,
        "answer_seconds": options.seconds,
        "prices": f"{settings.price_input} in, {settings.price_output} out",
        "prompts": PROMPT_VERSION,
        "questions": digest[:12],
        "searches": "recorded" if options.offline else "live",
    }


def identify(folder: Path, asked: dict[str, Any]) -> dict[str, Any]:
    path = folder / "run.json"
    if path.exists():
        kept = json.loads(path.read_text(encoding="utf-8"))
        for name, value in asked.items():
            if kept[name] != value:
                sys.exit(
                    f"error: {folder} holds a run with {name} {kept[name]!r}, and not {value!r}. "
                    "Take another folder."
                )
        return kept
    about = asked | {"run": uuid.uuid4().hex[:12], "commit": commit(), "started": now()}
    write(path, json.dumps(about, indent=1) + "\n")
    return about


def commit() -> str:
    def git(*words: str) -> str:
        done = subprocess.run(  # noqa: S603
            ["git", "-C", str(HERE), *words],  # noqa: S607
            capture_output=True,
            text=True,
            check=False,
        )
        return done.stdout.strip()

    changed = git("status", "--porcelain", "--untracked-files=no")
    return git("rev-parse", "--short=12", "HEAD") + (" with changes" if changed else "")


def now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def say(line: str) -> None:
    print(line, flush=True)


def left_to_ask(run: Run, options: argparse.Namespace, dev: list[dict]) -> int:
    """Answers that this start still has to make."""
    count = 0
    if "dev" in options.steps:
        count += len({q["id"] for q in dev} - answers.read_records(run.folder / "dev").keys())
    if "attacks" in options.steps:
        ids = {attack["id"] for attack in run.attacks}
        done = [len(found) for id_, found in read_attacks(run.folder).items() if id_ in ids]
        count += len(ids) * len(attacks.DEFENCES) - sum(done)
    if options.held_out_once:
        whole = 50 if run.about["provider"] == "openai" else STAND_IN
        count += whole - len(answers.read_records(run.folder / "held-out"))
    return count


async def start(options: argparse.Namespace, run: Run, dev: list[dict]) -> str:
    """The steps in order. Returns how the run ended."""
    ending = "stopped by an error or by hand. Give the same command to go on."
    try:
        if "smoke" in options.steps:
            say("1. smoke")
            seen = await smoke(run)
            say(f"  one answer: ${seen['cost_usd']:.5f}")
            count = left_to_ask(run, options, dev)
            whole, limit = seen["cost_usd"] * count, options.max_usd - run.usage.usd
            say(f"  the {count} answers to come take about ${whole:.2f}, and ${limit:.2f} is left")
            if whole > limit:
                raise Stopped(
                    f"at the smoke test's cost the rest takes about ${whole:.2f}, and ${limit:.2f} "
                    "of the limit is left. Raise --max-usd, or ask less."
                )
        if "dev" in options.steps:
            say("2. dev")
            await ask_all(run, "dev", dev)
        if "attacks" in options.steps:
            say("3. attacks")
            await attack_all(run)
        if options.held_out_once:
            say("4. held-out")
            await held_out(run)
        ending = "finished"
    except Stopped as stopped:
        ending = f"stopped: {stopped}"
    finally:
        await run.provider.close()
        path = make_report(run, ending)
        say(f"\n{ending}\n${run.usage.usd:.4f} counted\nreport: {path}")
    return ending


def main() -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--out", type=Path, help="folder of this run")
    parser.add_argument("--go", action="store_true", help="really run, and spend money")
    parser.add_argument("--max-usd", type=float, help="the most that the whole run may cost")
    parser.add_argument("--steps", nargs="+", choices=STEPS, default=list(STEPS))
    parser.add_argument("--subset", type=int, help="only so many development questions")
    parser.add_argument("--attack-subset", type=int, help="only so many attacks")
    parser.add_argument(
        "--held-out-once",
        action="store_true",
        help="also ask the 50 held-out questions. That is possible once, for good",
    )
    parser.add_argument("--url", help="a running AI service, for searches and tools")
    parser.add_argument("--places", type=Path, help="all places, instead of DATABASE_URL")
    parser.add_argument("--offline", action="store_true", help="rehearse with a scripted model")
    parser.add_argument("--delay", type=float, default=0, help="offline: seconds for one call")
    parser.add_argument("--seconds", type=float, default=75, help="for one answer")
    parser.add_argument("--at-once", type=int, default=4, help="attacks at the same time")
    parser.add_argument("--compare", type=Path, nargs="+", help="folders of finished runs")
    options = parser.parse_args()
    if options.compare:
        say(compare(options.compare))
        return 0
    if not options.out:
        parser.error("--out is required")

    settings = scripted_settings() if options.offline else real_settings()
    if settings.provider == "none":
        parser.error("ANSWER_MODEL_PROVIDER is none. Set it, or rehearse with --offline")
    name = "fake" if options.offline else settings.provider
    questions, judgments = (load(HERE / f"{n}.jsonl") for n in ("questions", "judgments"))
    dev = [question for question in questions if question["split"] == "dev"]
    if options.offline:
        dev = [q for q in dev if (RECORDINGS / f"{q['id']}.json").exists()]
    dev = chosen(dev, options.subset) if options.subset else dev
    plan(options, settings, name, len(dev))
    if not options.go:
        say("\nNothing was run. Add --go.")
        return 0
    if options.max_usd is None:
        if name == "openai":
            parser.error("--max-usd is required: the most that this run may cost")
        options.max_usd = 1
    if not options.offline and not (options.url and (options.places or os.getenv("DATABASE_URL"))):
        parser.error("--url, and DATABASE_URL or --places, are required. scripts/launch-run.sh")

    options.out.mkdir(parents=True, exist_ok=True)
    with (options.out / "lock").open("w") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            sys.exit(f"error: another process works in {options.out}")
        return begin(options, settings, name, questions, judgments, {q["id"] for q in dev})


def begin(
    options: argparse.Namespace,
    settings: ModelSettings,
    name: str,
    questions: list[dict],
    judgments: list[dict],
    asked: set[str],
) -> int:
    about = identify(options.out, about_run(options, settings, name))
    rows, renames = read_world(options)
    titles = {row[0]: row[1] for row in rows}
    there = set(titles.values())
    questions, judgments = moves.follow(questions, judgments, there, renames)
    if not options.offline and (gone := moves.missing(questions, judgments, there)):
        # No single title: one could be from a held-out question.
        sys.exit(f"error: {len(gone)} labelled places are not in the database: evals/moves.py")
    if options.offline:
        provider: Provider = ScriptedModel(options.delay)
    else:
        from travelamulet_ai.llm.responses import ResponsesProvider

        provider = ResponsesProvider(settings)
    usage = RunUsage(options.out / "spend.json")
    live = HttpWorld(options.url) if options.url else None
    run = Run(
        folder=options.out,
        about=about,
        settings=settings,
        provider=provider,
        usage=usage,
        # The number of answers has no limit here. The money has.
        budget=Budget(usage, sys.maxsize, options.max_usd),  # type: ignore[arg-type]
        regions=Regions(rows),
        titles=titles,
        questions=questions,
        judgments=judgments,
        world_of=lambda q: live or RecordedWorld(Recording.load(RECORDINGS / f"{q['id']}.json")),
        seconds=options.seconds,
        at_once=options.at_once,
        attacks=some_attacks(options.attack_subset),
    )
    if options.offline:
        run.questions = [q for q in questions if (RECORDINGS / f"{q['id']}.json").exists()]
    dev = [question for question in questions if question["id"] in asked]
    return 0 if asyncio.run(start(options, run, dev)) == "finished" else 1


if __name__ == "__main__":
    sys.exit(main())
