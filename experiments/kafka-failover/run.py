#!/usr/bin/env python3
"""Break a temporary three-broker Kafka under the real pipeline, and count what became of each
message. README.md says how to run it.
"""

import argparse
import json
import os
import re
import shutil
import signal
import statistics
import subprocess
import sys
import time
from datetime import UTC, datetime
from itertools import pairwise
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent
BUILD = HERE / ".build"
COMPOSE = ["docker", "compose", "-f", str(HERE / "compose.yaml")]
PROJECT = "amulet-failover"
NETWORKS = {"clients": "198.18.77.1", "brokers": "198.18.78.1"}
EDITS = "wiki.edits"
RATE = 40


def run(*command: str, check: bool = True, quiet: bool = False) -> str:
    done = subprocess.run(command, capture_output=True, text=True, check=False)
    if check and done.returncode:
        raise RuntimeError(f"{' '.join(command)}\n{done.stdout}{done.stderr}")
    if not quiet and done.returncode:
        say(done.stderr.strip())
    return done.stdout


def say(text: str) -> None:
    print(f"{datetime.now():%H:%M:%S} {text}", flush=True)


def driver(*arguments: str, check: bool = True, quiet: bool = False) -> str:
    return run(
        *COMPOSE, "exec", "-T", "driver", "/build/driver", *arguments, check=check, quiet=quiet
    )


def state() -> dict:
    text = driver("state", check=False, quiet=True)
    return json.loads(text) if text else {"controller": -1, "complete": False, "partitions": []}


def until(what: str, ready, seconds: float = 120) -> None:
    end = time.monotonic() + seconds
    while not ready():
        if time.monotonic() > end:
            raise RuntimeError(f"gave up waiting: {what}")
        time.sleep(0.3)


def container(broker: int) -> str:
    return f"{PROJECT}-kafka{broker}-1"


# --- What can happen to a broker. Each is done to a process or network of this experiment only. ---


def kill(broker: int) -> None:
    run("docker", "exec", container(broker), "sh", "-c", "kill -9 $(cat /tmp/pid)")


def stop_gently(broker: int) -> None:
    run("docker", "exec", container(broker), "sh", "-c", "kill $(cat /tmp/pid)")
    until(f"broker {broker} ends", lambda: not alive(broker), 60)


def alive(broker: int) -> bool:
    check = "kill -0 $(cat /tmp/pid) 2>/dev/null && echo yes"
    return "yes" in run(
        "docker", "exec", container(broker), "sh", "-c", check, check=False, quiet=True
    )


def start(broker: int) -> None:
    until(f"broker {broker} is gone", lambda: not alive(broker), 10)
    # The shell deletes the file when the process has ended, a moment after that.
    time.sleep(0.5)
    run("docker", "exec", container(broker), "touch", "/tmp/run")


def disconnect(broker: int, *networks: str) -> None:
    for network in networks:
        run("docker", "network", "disconnect", f"{PROJECT}_{network}", container(broker))


def connect(broker: int, *networks: str) -> None:
    for network in networks:
        alias = f"kafka{broker}" + ("-brokers" if network == "brokers" else "")
        address = f"{NETWORKS[network]}{broker}"
        run("docker", "network", "connect", "--ip", address, "--alias", alias,
            f"{PROJECT}_{network}", container(broker))  # fmt: skip


# --- The failures. Each returns the times that matter, in Unix milliseconds. ---


def now_ms() -> int:
    return time.time_ns() // 1_000_000


def leads(before: dict, broker: int) -> int:
    return sum(p["leader"] == broker for p in before["partitions"])


def pick_leader(before: dict) -> int:
    """A broker that leads a part of the busiest topic, and that does not lead the controllers."""
    leaders = [p["leader"] for p in before["partitions"] if p["topic"] == EDITS]
    return next(b for b in leaders if b != before["controller"])


def nothing(_: dict) -> dict:
    return {}


def kill_leader(before: dict) -> dict:
    broker = pick_leader(before)
    fault = now_ms()
    kill(broker)
    time.sleep(25)
    healed = now_ms()
    start(broker)
    return {"fault": fault, "healed": healed, "broker": broker}


def kill_controller(before: dict) -> dict:
    broker = before["controller"]
    fault = now_ms()
    kill(broker)
    time.sleep(25)
    after = state()["controller"]
    healed = now_ms()
    start(broker)
    return {"fault": fault, "healed": healed, "broker": broker, "next_controller": after}


def kill_two(before: dict, seconds: float = 30) -> dict:
    first = pick_leader(before)
    second = next(b for b in (1, 2, 3) if b not in (first, before["controller"]))
    fault = now_ms()
    kill(first)
    kill(second)
    time.sleep(seconds)
    healed = now_ms()
    start(first)
    time.sleep(15)
    start(second)
    return {
        "fault": fault,
        "healed": healed,
        "broker": [first, second],
        "refused_until_healed": True,
    }


def kill_two_for_long(before: dict) -> dict:
    return kill_two(before, 90)


def isolate(before: dict) -> dict:
    """The broker reaches nobody and nobody reaches it."""
    return partition(before, "clients", "brokers")


def isolate_from_brokers(before: dict) -> dict:
    """Clients still reach it, so the old leader can still say yes to them."""
    return partition(before, "brokers")


def partition(before: dict, *networks: str) -> dict:
    broker = pick_leader(before)
    fault = now_ms()
    disconnect(broker, *networks)
    time.sleep(30)
    healed = now_ms()
    connect(broker, *networks)
    return {"fault": fault, "healed": healed, "broker": broker}


def rolling_restart(_: dict) -> dict:
    fault = now_ms()
    for broker in (1, 2, 3):
        stop_gently(broker)
        start(broker)
        until(f"broker {broker} has caught up", lambda: alive(broker) and state()["complete"])
    return {"fault": fault, "healed": now_ms(), "broker": [1, 2, 3]}


# name: what to do, and how long events arrive, in seconds.
SCENARIOS = {
    "no-failure": (nothing, 60),
    "a-kill-leader": (kill_leader, 75),
    "b-kill-two": (kill_two, 100),
    "b-kill-two-90s": (kill_two_for_long, 150),
    "c-kill-controller": (kill_controller, 75),
    "d-isolate": (isolate, 80),
    "d-isolate-from-brokers": (isolate_from_brokers, 80),
    "e-rolling-restart": (rolling_restart, 110),
}


def measure(name: str, number: int, base: int) -> dict:
    act, seconds = SCENARIOS[name]
    folder = BUILD / "results" / f"{name}-{number}"
    shutil.rmtree(folder, ignore_errors=True)
    folder.mkdir(parents=True)
    inside = f"/build/results/{folder.name}"

    driver("elect", check=False, quiet=True)
    until("all copies are in sync", lambda: state()["complete"])
    before = state()
    since = f"{datetime.now(UTC):%Y-%m-%dT%H:%M:%SZ}"

    with (folder / "feed.log").open("w") as log:
        feed = subprocess.Popen(
            [*COMPOSE, "exec", "-T", "driver", "/build/driver", "feed", "-base", str(base),
             "-seconds", str(seconds), "-rate", str(RATE), "-out", inside],
            stdout=log, stderr=log,
        )  # fmt: skip
        time.sleep(15)
        times = act(before)
        code = feed.wait(timeout=400)

    until("all copies are in sync", lambda: state()["complete"], 180)
    report = json.loads(driver("audit", "-out", inside))
    logs = run(*COMPOSE, "logs", "--no-log-prefix", "--since", since, "filter", "relay", "worker")
    (folder / "pipeline.log").write_text(logs)
    report |= {"scenario": name, "run": number, "feed_exit": code, "times": times}
    report["handled"] = count_handled(logs, base)
    report["log"] = summarise(logs)
    report["kafka_said"] = kafka_said(folder / "feed.log")
    report |= timing(folder, times)
    report["order_before"] = [p for p in before["partitions"] if not p["topic"].startswith("__")]
    (folder / "result.json").write_text(json.dumps(report, indent=2))
    return report


def lines_of(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text().splitlines()]


def timing(folder: Path, times: dict) -> dict:
    acks = sorted(line["at_ms"] for line in lines_of(folder / "acked.jsonl") if "error" not in line)
    pauses = [(b - a, a, b) for a, b in pairwise(acks)]
    if not times:
        return {"longest_pause": max(pauses)[0] / 1000}
    found = {
        "longest_pause": max(p for p in pauses if p[2] > times["fault"])[0] / 1000,
        "acked_while_broken": sum(times["fault"] + 1000 < at < times["healed"] for at in acks),
        "resumed_after_healing": None,
    }
    if times.get("refused_until_healed"):
        found["resumed_after_healing"] = (
            min(at for at in acks if at > times["healed"]) - times["healed"]
        ) / 1000
    return found


def parsed(logs: str) -> list[dict]:
    entries = []
    for line in logs.splitlines():
        try:
            entry = json.loads(line)
        except ValueError:
            entry = {"msg": re.sub(r"\d+", "#", line)[:120], "level": "raw"}
        if isinstance(entry, dict):
            entries.append(entry)
    return entries


def message_of(entry: dict) -> str:
    return str(entry.get("msg") or entry.get("message") or "")


def count_handled(logs: str, base: int) -> dict:
    """How often the consumers did their work, copies included."""
    entries = parsed(logs)
    changes = [
        e for e in entries if message_of(e) == "page change handled" and e["revision_id"] >= base
    ]
    return {
        "changes": len(changes),
        "changes_recognised_as_copies": sum(e["outcome"] == "repeated" for e in changes),
        "requests": sum(message_of(e) == "page updated" for e in entries),
    }


def summarise(logs: str) -> dict[str, int]:
    """Every kind of line that is not routine, and how often it came."""
    counts: dict[str, int] = {}
    for entry in parsed(logs):
        level = str(entry.get("level", "")).upper()
        if level in ("INFO", "DEBUG"):
            continue
        reason = str(entry.get("error") or entry.get("cause") or entry.get("reason") or "")
        text = re.sub(r"\d[\d.:]*", "#", f"{level} {message_of(entry)}: {reason}")[:200]
        counts[text] = counts.get(text, 0) + 1
    return dict(sorted(counts.items(), key=lambda item: -item[1])[:20])


def kafka_said(path: Path) -> dict[str, int]:
    """Why the feed's client had to send again, in its own words."""
    counts: dict[str, int] = {}
    for reason in re.findall(r"produce request failed.*?err: (.*)", path.read_text()):
        text = re.sub(r"\d[\d.:]*", "#", reason)[:120]
        counts[text] = counts.get(text, 0) + 1
    return counts


# --- What the settings are worth. Messages of their own, sent one by one. ---


def write(topic: str, acks: str, out: str, first: int, *more: str) -> subprocess.Popen:
    return subprocess.Popen(
        [*COMPOSE, "exec", "-T", "driver", "/build/driver", "write", "-topic", topic,
         "-acks", acks, "-from", str(first), "-out", f"/build/results/{out}", *more],
        stdout=subprocess.PIPE, text=True,
    )  # fmt: skip


def finish(process: subprocess.Popen) -> dict:
    out, _ = process.communicate(timeout=300)
    return json.loads(out)


def leader_of(topic: str) -> int:
    return next((p["leader"] for p in state()["partitions"] if p["topic"] == topic), -1)


def in_sync(topic: str) -> list[int]:
    return next((p["in_sync"] for p in state()["partitions"] if p["topic"] == topic), [])


def unclean(number: int, minimum: int, allowed: bool) -> dict:
    """The last copy that is up to date dies, and an older copy comes back first.

    The topic has two copies, so that two of the three controllers can stay.
    """
    topic = f"unclean-{number}-{minimum}-{str(allowed).lower()}"
    settings = (
        f"min.insync.replicas={minimum},unclean.leader.election.enable={str(allowed).lower()}"
    )
    until("all copies are in sync", lambda: state()["complete"])
    driver("topic", "-name", topic, "-on", "1,2", "-config", settings)
    until("the topic is there", lambda: len(in_sync(topic)) == 2)
    finish(write(topic, "all", f"{topic}-1.jsonl", 0, "-count", "100"))

    kill(2)
    until("copy 2 is out of sync", lambda: in_sync(topic) == [1])
    alone = finish(write(topic, "all", f"{topic}-2.jsonl", 1000, "-count", "100"))
    kill(1)
    # Without broker 2 the controllers have no majority and can note nothing.
    start(2)
    until("broker 2 is back", lambda: has_joined(2))
    until("broker 1 is seen as gone", lambda: leader_of(topic) != 1)
    time.sleep(5)
    leader = leader_of(topic)
    old = finish(write(topic, "all", f"{topic}-3.jsonl", 2000, "-count", "5"))
    start(1)
    until("all copies are in sync", lambda: state()["complete"])
    files = [f"/build/results/{topic}-{part}.jsonl" for part in (1, 2, 3)]
    return {
        "min_insync_replicas": minimum, "unclean_allowed": allowed, "run": number,
        "answers_with_one_copy": alone, "leader_with_only_the_old_copy": leader,
        "answers_with_only_the_old_copy": old,
    } | json.loads(driver("check", "-topic", topic, *files))  # fmt: skip


def has_joined(broker: int) -> bool:
    return any(broker in p["in_sync"] for p in state()["partitions"] if p["topic"].startswith("__"))


def compare_acks(number: int) -> dict:
    """Cut a leader off from the other brokers but not from its clients."""
    topics = {acks: f"acks-{number}-{acks}" for acks in ("all", "one")}
    until("all copies are in sync", lambda: state()["complete"])
    for topic in topics.values():
        driver("topic", "-name", topic, "-on", "1,2,3", "-config", "min.insync.replicas=2")
    until("the topics are there", lambda: all(len(in_sync(t)) == 3 for t in topics.values()))
    writers = {
        acks: write(topic, acks, f"{topic}.jsonl", 0, "-seconds", "45")
        for acks, topic in topics.items()
    }
    time.sleep(8)
    disconnect(1, "brokers")
    time.sleep(25)
    connect(1, "brokers")
    answers = {acks: finish(writer) for acks, writer in writers.items()}
    until("all copies are in sync", lambda: state()["complete"])
    return {"run": number} | {
        acks: {"answers": answers[acks]}
        | json.loads(driver("check", "-topic", topic, f"/build/results/{topic}.jsonl"))
        for acks, topic in topics.items()
    }


# --- Setup and the report. ---


def set_up(dump: Path, articles: int) -> None:
    BUILD.mkdir(exist_ok=True)
    (BUILD / "results").mkdir(exist_ok=True)
    say("building")
    arch = run("docker", "version", "--format", "{{.Server.Arch}}").strip()
    environment = os.environ | {"GOOS": "linux", "GOARCH": arch, "CGO_ENABLED": "0"}
    for arguments in (
        ["./cmd/pipeline"],
        ["-tags", "failover", "./experiments/kafka-failover/driver"],
    ):
        subprocess.run(
            ["go", "build", "-o", f"{BUILD}/", *arguments], cwd=ROOT, env=environment, check=True
        )
    run(*COMPOSE, "build", "worker")
    if not (BUILD / "sample.xml").exists():
        run(
            sys.executable,
            "-I",
            str(HERE / "sample.py"),
            str(dump),
            str(BUILD / "sample.xml"),
            str(articles),
        )
    say("starting Kafka and PostgreSQL")
    run(*COMPOSE, "up", "--detach", "kafka1", "kafka2", "kafka3", "postgres", "driver")
    until("PostgreSQL", lambda: "accepting" in run(
        *COMPOSE, "exec", "-T", "postgres", "pg_isready", "--host", "127.0.0.1", check=False, quiet=True))  # fmt: skip
    driver("migrate")
    until("three brokers", lambda: state_brokers() == 3)
    driver("topics")
    say("loading the articles")
    say(run(*COMPOSE, "run", "--rm", "prepare").strip())
    run(*COMPOSE, "up", "--detach", "filter", "relay", "worker")
    # The first run lets the worker settle its derived data, and Kafka make its own topics.
    warm = measure("no-failure", 0, 1_000_000)
    say(f"ready: {warm['content'][:20]}")


def state_brokers() -> int:
    ready = 0
    for broker in (1, 2, 3):
        logs = run("docker", "logs", container(broker), check=False, quiet=True)
        ready += "Kafka Server started" in logs
    return ready


def clean_up() -> None:
    """Remove what this experiment made, and nothing else."""
    run(
        *COMPOSE,
        "--profile",
        "prepare",
        "down",
        "--volumes",
        "--remove-orphans",
        "--timeout",
        "2",
        "--rmi",
        "local",
    )
    run("docker", "image", "rm", "amulet-failover-ai", check=False, quiet=True)


def spread(values: list) -> str:
    known = [v for v in values if v is not None]
    if not known:
        return "-"
    low, high = min(known), max(known)
    return f"{low:g}" if low == high else f"{low:g} / {statistics.median(known):g} / {high:g}"


def report() -> str:
    """The tables: lowest / middle / highest of the runs."""
    results = [json.loads(p.read_text()) for p in sorted((BUILD / "results").glob("*/result.json"))]
    out = ["| Scenario | Runs | Events | Lost | Copies feed; requests; changes | Disorder | Pause s | Resumed s | Late until s | Slowest s |",
           "|" + " --- |" * 10]  # fmt: skip
    for name in SCENARIOS:
        runs = [r for r in results if r["scenario"] == name and r["run"] > 0]
        if not runs:
            continue
        topics = list(runs[0]["topics"])
        lost = [sum(t["lost"] for t in r["topics"].values()) + r["edits_lost"] + r["never_searchable"]
                + r["outbox_unsent"] for r in runs]  # fmt: skip
        copies = "; ".join(spread([r["topics"][t]["duplicated"] for r in runs]) for t in topics)
        late = [
            max(r["last_late_ms"] - r["times"]["fault"], 0) / 1000 if r["times"] else None
            for r in runs
        ]
        row = [name, len(runs), sum(r["emitted"] for r in runs), spread(lost), copies,
               spread([sum(t["disordered"] for t in r["topics"].values()) for r in runs]),
               spread([round(r["longest_pause"], 1) for r in runs]),
               spread([r.get("resumed_after_healing") for r in runs]),
               spread([round(v, 1) if v is not None else None for v in late]),
               spread([round(r["delay_max"], 1) for r in runs])]  # fmt: skip
        out.append("| " + " | ".join(str(cell) for cell in row) + " |")
    contents = {r["content"] for r in results}
    out.append(f"\nDistinct states of places, passages, and vectors over all runs: {len(contents)}")
    out.append(f"Dead letters: {sum(r['dead_letters'] for r in results)}")
    settings = BUILD / "results" / "settings.json"
    if settings.exists():
        found = json.loads(settings.read_text())
        out += ["\n| min.insync.replicas | Unclean election | Acknowledged and lost, of the 100 that one copy had "
                "| Refused with one copy | Leader with only the old copy |", "|" + " --- |" * 5]  # fmt: skip
        for key in dict.fromkeys(
            (r["min_insync_replicas"], r["unclean_allowed"]) for r in found["unclean"]
        ):
            runs = [
                r
                for r in found["unclean"]
                if (r["min_insync_replicas"], r["unclean_allowed"]) == key
            ]
            refused = [100 - r["answers_with_one_copy"].get("acknowledged", 0) for r in runs]
            row = [key[0], key[1], spread([r["acknowledged_and_lost"] for r in runs]), spread(refused),
                   spread([r["leader_with_only_the_old_copy"] for r in runs])]  # fmt: skip
            out.append("| " + " | ".join(str(cell) for cell in row) + " |")
        out += ["\n| acks | Acknowledged | Acknowledged and lost | Refused |", "|" + " --- |" * 4]
        for acks in ("all", "one"):
            runs = [r[acks] for r in found["acks"]]
            row = [
                acks,
                *(
                    spread([r[k] for r in runs])
                    for k in ("acknowledged", "acknowledged_and_lost", "refused")
                ),
            ]
            out.append("| " + " | ".join(str(cell) for cell in row) + " |")
    return "\n".join(out)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("dump", type=Path, nargs="?", help="enwikivoyage-…-pages-articles.xml.bz2")
    parser.add_argument("--articles", type=int, default=250)
    parser.add_argument("--runs", type=int, default=3)
    parser.add_argument("--only", nargs="*", default=[*SCENARIOS, "f-unclean", "acks"])
    parser.add_argument("--keep", action="store_true", help="leave the containers for another look")
    parser.add_argument("--reuse", action="store_true", help="use the containers of --keep")
    parser.add_argument("--report", action="store_true", help="only print the results so far")
    parser.add_argument("--clean", action="store_true", help="only remove the containers")
    options = parser.parse_args()
    if options.report:
        print(report())
        return
    if options.clean:
        clean_up()
        return
    if not options.reuse and options.dump is None:
        parser.error("the dump is missing")
    # So that `kill` cleans up too.
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(1))
    try:
        if not options.reuse:
            clean_up()
            shutil.rmtree(BUILD / "results", ignore_errors=True)
            set_up(options.dump.resolve(), options.articles)
        # Never the same numbers twice, also with --reuse.
        base = int(time.time()) * 100_000
        for number in range(1, options.runs + 1):
            for name in SCENARIOS:
                if name in options.only:
                    base += 100_000
                    r = measure(name, number, base)
                    say(f"{name} {number}: "
                        + json.dumps({k: r[k] for k in ("emitted", "edits_lost", "never_searchable", "longest_pause", "delay_max", "topics")}))  # fmt: skip
        found: dict = {"unclean": [], "acks": []}
        for _ in range(options.runs):
            if "f-unclean" in options.only:
                for minimum, allowed in ((1, False), (1, True), (2, False), (2, True)):
                    found["unclean"].append(unclean(int(time.time()), minimum, allowed))
                    say(json.dumps(found["unclean"][-1]))
            if "acks" in options.only:
                found["acks"].append(compare_acks(int(time.time())))
                say(json.dumps(found["acks"][-1]))
        if found["unclean"] or found["acks"]:
            (BUILD / "results" / "settings.json").write_text(json.dumps(found, indent=1))
        print(report())
    finally:
        if not options.keep:
            clean_up()


if __name__ == "__main__":
    main()
