"""The launch run with a scripted model: what must hold when it costs money."""

import asyncio
import json
import sys
from pathlib import Path

import pytest

EVALS = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(EVALS), str(EVALS / "tools")]

from travelamulet_ai.llm.provider import ProviderError
from travelamulet_ai.llm.types import Unavailable

import answers
import launch

QUICK = ("--offline", "--go", "--subset", "4", "--attack-subset", "2", "--max-usd", "1")


@pytest.fixture(autouse=True)
def no_settings(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    for name in ("ANSWER_MODEL_PROVIDER", "ANSWER_MODEL", "DATABASE_URL", "OPENAI_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    # Whatever goes wrong in a test, the real mark is not touched.
    monkeypatch.setattr(launch, "HELD_OUT_MARKER", tmp_path / "held-out-run.json")


def start(monkeypatch: pytest.MonkeyPatch, *words: object) -> int:
    monkeypatch.setattr(sys, "argv", ["launch.py", *map(str, words)])
    return launch.main()


def calls(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """The schema of every call that reaches the model from now on."""
    made: list[str] = []
    real = launch.ScriptedModel.stream

    def stream(self, call):
        made.append(call.schema[0] if call.schema else "text")
        return real(self, call)

    monkeypatch.setattr(launch.ScriptedModel, "stream", stream)
    return made


def test_nothing_runs_without_go(monkeypatch, tmp_path, capsys) -> None:
    made = calls(monkeypatch)
    assert start(monkeypatch, "--out", tmp_path / "run", "--offline") == 0
    assert made == []
    assert not (tmp_path / "run").exists()
    said = capsys.readouterr().out
    assert "Nothing was run" in said
    assert "ROUGH estimate" in said


def test_a_rehearsal_says_so_above_every_table(monkeypatch, tmp_path) -> None:
    folder = tmp_path / "run"
    assert start(monkeypatch, "--out", folder, *QUICK, "--held-out-once") == 0
    text = (folder / "report-fake-scripted.md").read_text(encoding="utf-8")
    titles = [line for line in text.split("\n") if line.startswith("#")]
    assert len(titles) == 4
    assert all("REHEARSAL, fake" in title for title in titles)
    found = json.loads((folder / "report.json").read_text(encoding="utf-8"))
    assert found["ended"] == "finished"
    assert found["dev"]["questions"] == 4
    assert found["held_out"]["questions"] == launch.STAND_IN
    assert found["held_out"]["false_declines"] == 0  # A count, and not which question.
    assert {name: got["tried"] for name, got in found["attacks"].items()} == dict.fromkeys(
        ("on", "off", "code"), 2
    )
    # What the guard counted is what the answers cost, and the two calls of the smoke test.
    spent = sum(found["attacks"][name]["cost_usd"] for name in ("on", "off", "code"))
    spent += found["dev"]["cost_usd"] + found["held_out"]["cost_usd"] + found["smoke"]["cost_usd"]
    assert found["counted_usd"] == pytest.approx(spent, abs=0.001)
    assert launch.compare([folder, folder]).count("REHEARSAL") == 1
    assert not launch.HELD_OUT_MARKER.exists()


def test_a_run_goes_on_where_it_stopped(monkeypatch, tmp_path) -> None:
    folder = tmp_path / "run"
    start(monkeypatch, "--out", folder, *QUICK, "--steps", "smoke", "dev", "--subset", "2")
    made = calls(monkeypatch)
    assert start(monkeypatch, "--out", folder, *QUICK, "--steps", "smoke", "dev") == 0
    assert made.count("QuestionRead") == 2
    assert "text" not in made
    monkeypatch.setenv("ANSWER_REASONING_EFFORT", "high")
    with pytest.raises(SystemExit, match="reasoning_effort"):
        start(monkeypatch, "--out", folder, *QUICK)


def test_the_limit_holds_across_starts(monkeypatch, tmp_path) -> None:
    folder = tmp_path / "run"
    words = ("--out", folder, "--offline", "--go", "--steps", "dev", "--max-usd", "0.06")
    assert start(monkeypatch, *words) == 1
    counted = launch.RunUsage(folder / "spend.json").usd
    assert 0.03 < counted <= 0.06
    asked = len(answers.read_records(folder / "dev"))
    assert 0 < asked < 30
    made = calls(monkeypatch)
    assert start(monkeypatch, *words) == 1
    assert len(made) <= 3
    assert launch.RunUsage(folder / "spend.json").usd <= 0.06
    # An answer that the limit cut short is not a result.
    assert all(not r["model_failures"] for r in answers.read_records(folder / "dev").values())
    assert "higher --max-usd" in json.loads((folder / "report.json").read_text())["ended"]


@pytest.mark.parametrize(
    ("detail", "advice"),
    [("404 model_not_found", "ANSWER_MODEL"), ("400 invalid_json_schema", "schema")],
)
def test_a_refused_model_costs_one_call(monkeypatch, tmp_path, capsys, detail, advice) -> None:
    made = []

    async def stream(self, call):  # noqa: ARG001
        made.append(call)
        raise ProviderError("rejected", retryable=False, may_be_billed=False, detail=detail)
        yield

    monkeypatch.setattr(launch.ScriptedModel, "stream", stream)
    assert start(monkeypatch, "--out", tmp_path / "run", *QUICK) == 1
    assert len(made) == 1
    said = capsys.readouterr().out
    assert detail in said
    assert advice in said
    assert "$0.0000 counted" in said


def test_an_outage_stops_the_run_and_leaves_no_results(monkeypatch, tmp_path) -> None:
    folder = tmp_path / "run"
    assert start(monkeypatch, "--out", folder, *QUICK, "--steps", "smoke") == 0
    real = launch.ScriptedModel.stream

    async def stream(self, call):  # noqa: ARG001
        raise ProviderError("rate_limited", retryable=False, may_be_billed=False, detail="429 x")
        yield

    monkeypatch.setattr(launch.ScriptedModel, "stream", stream)
    assert start(monkeypatch, "--out", folder, *QUICK) == 1
    assert answers.read_records(folder / "dev") == {}
    monkeypatch.setattr(launch.ScriptedModel, "stream", real)
    assert start(monkeypatch, "--out", folder, *QUICK) == 0
    assert len(answers.read_records(folder / "dev")) == 4


def about(run: str) -> dict:
    names = ("reasoning_effort", "prompts", "questions", "commit")
    return {"run": run, "provider": "openai", "model": "m"} | dict.fromkeys(names, "x")


def test_the_held_out_questions_are_asked_by_one_run() -> None:
    marker = launch.HELD_OUT_MARKER
    assert launch.claim_held_out(marker, about("first"))
    # It broke off: the same run may go on, and no other may begin.
    assert launch.claim_held_out(marker, about("first"))
    with pytest.raises(launch.Stopped, match="asked once"):
        launch.claim_held_out(marker, about("second"))
    launch.finish_held_out(marker)
    assert not launch.claim_held_out(marker, about("first"))
    with pytest.raises(launch.Stopped, match="asked once"):
        launch.claim_held_out(marker, about("second"))


def test_the_held_out_questions_come_last(tmp_path) -> None:
    class OpenAIRun:
        about = about("first")
        folder = tmp_path

        @staticmethod
        def split(name: str) -> list[dict]:
            return [{"id": f"{name}-{n}"} for n in range(3)]

    with pytest.raises(launch.Stopped, match="first all development questions"):
        asyncio.run(launch.held_out(OpenAIRun()))  # type: ignore[arg-type]
    assert not launch.HELD_OUT_MARKER.exists()


def test_money_needs_a_limit(monkeypatch, tmp_path, capsys) -> None:
    settings = {
        "ANSWER_MODEL_PROVIDER": "openai",
        "ANSWER_MODEL": "m",
        "OPENAI_API_KEY": "secret-key",
        "ANSWER_PRICE_INPUT": "1",
        "ANSWER_PRICE_OUTPUT": "2",
    }
    for name, value in settings.items():
        monkeypatch.setenv(name, value)
    with pytest.raises(SystemExit):
        start(monkeypatch, "--out", tmp_path / "run", "--go")
    said = capsys.readouterr()
    assert "--max-usd is required" in said.err
    assert "secret-key" not in said.out + said.err


def test_the_subset_has_every_kind() -> None:
    dev = [q for q in launch.load(EVALS / "questions.jsonl") if q["split"] == "dev"]
    some = launch.chosen(dev, 20)
    assert len(some) == 20
    kinds = [question["kind"] for question in some]
    assert min(kinds.count(kind) for kind in set(kinds)) >= 3
    assert len(set(kinds)) == 6
    assert launch.chosen(dev, 20) == some


def test_the_guard_counts_in_a_file(tmp_path) -> None:
    async def use() -> None:
        budget = launch.Budget(launch.RunUsage(tmp_path / "s.json"), 10**9, 0.001)
        first = await budget.reserve(900_000, starts_answer=True)
        assert isinstance(await budget.reserve(200_000, starts_answer=True), Unavailable)
        assert not isinstance(first, Unavailable)
        await budget.settle(first, 100_000, answered=True)

    asyncio.run(use())
    assert launch.RunUsage(tmp_path / "s.json").usd == pytest.approx(0.0001)


def test_an_answer_whose_time_is_up_is_counted(monkeypatch, tmp_path) -> None:
    folder = tmp_path / "run"
    slow = ("--steps", "dev", "--subset", "1", "--delay", "5", "--seconds", "0.5")
    assert start(monkeypatch, "--out", folder, *QUICK, *slow) == 0
    (record,) = answers.read_records(folder / "dev").values()
    assert record["model_failures"] == ["timeout"]
    assert record["ending"] == "search_only"
