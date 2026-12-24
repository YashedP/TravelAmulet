"""Build and switch index versions: python -m travelamulet_ai.embed COMMAND

build     embed every passage that has no vector yet, index them, and mark the version ready
activate  make search read a version
retire    stop filling a version that search does not read
list      show every version
drop      delete a version and its vectors
"""

import argparse
import os
import sys
import time
from collections.abc import Callable

import psycopg

from travelamulet_ai.corpus import NO_TIME_LIMIT
from travelamulet_ai.embedding import DEFAULT_MODEL, MODELS, OnnxEmbedder
from travelamulet_ai.index_versions import (
    IndexVersion,
    IndexVersionError,
    activate,
    count_missing,
    create_version,
    drop_version,
    embed_missing,
    finish_build,
    list_versions,
    retire,
)


def pick_version(
    connection: psycopg.Connection, model_name: str, *, new: bool = False
) -> IndexVersion:
    """Continue the model's newest version, or start one."""
    existing = [v for v in list_versions(connection) if v.model == model_name]
    if existing and not new:
        return existing[-1]
    return create_version(connection, MODELS[model_name])


def build(connection: psycopg.Connection, options: argparse.Namespace) -> None:
    version = pick_version(connection, options.model, new=options.new)
    missing = count_missing(connection, version)
    say(f"version {version.id} ({version.model}, {version.status}): {missing:,} passages to embed")
    if missing:
        embedder = OnnxEmbedder(MODELS[version.model], coreml=options.coreml)
        started = time.monotonic()
        done = embed_missing(connection, version, embedder, options.limit, show_progress(started))
        seconds = time.monotonic() - started
        say(f"embedded {done:,} passages in {seconds:,.0f} s ({done / seconds:.0f} per second)")
        if done < missing:
            say(f"{count_missing(connection, version):,} are left. Run the command again.")
            return
    started = time.monotonic()
    finish_build(connection, version, options.index_memory)
    say(f"index built in {time.monotonic() - started:,.0f} s. Version {version.id} is complete.")


def show_progress(started: float) -> Callable[[int, int], None]:
    def show(done: int, total: int) -> None:
        rate = done / (time.monotonic() - started)
        minutes = (total - done) / rate / 60
        say(f"{done:,} of {total:,}, {rate:.0f} per second, {minutes:.0f} min left")

    return show


def show_versions(connection: psycopg.Connection) -> None:
    for v in list_versions(connection):
        say(
            f"{v.id}  {v.status:<9}{v.model}  {v.dimensions} dimensions  {v.created_at:%Y-%m-%d}  "
            f"{count_missing(connection, v):,} vectors missing"
        )


def say(line: str) -> None:
    sys.stdout.write(f"{line}\n")
    sys.stdout.flush()


def main() -> None:
    parser = argparse.ArgumentParser(
        prog="python -m travelamulet_ai.embed",
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    commands = parser.add_subparsers(dest="command", required=True)
    builder = commands.add_parser("build")
    builder.add_argument("--model", choices=MODELS, default=DEFAULT_MODEL)
    builder.add_argument("--new", action="store_true", help="start a version even if one exists")
    builder.add_argument("--limit", type=int, help="stop after this many passages")
    builder.add_argument("--coreml", action="store_true", help="use the GPU of an Apple computer")
    builder.add_argument(
        "--index-memory", default="256MB", help="maintenance_work_mem while indexing"
    )
    commands.add_parser("list")
    for name in ("activate", "retire", "drop"):
        command = commands.add_parser(name)
        command.add_argument("version", type=int)
        if name == "activate":
            command.add_argument(
                "--keep-old",
                action="store_true",
                help="go on filling the version it replaces, for the way back",
            )
    options = parser.parse_args()

    url = os.environ.get("DATABASE_URL")
    if not url:
        parser.error("DATABASE_URL is not set")
    with psycopg.connect(url, autocommit=True, options=NO_TIME_LIMIT) as connection:
        try:
            match options.command:
                case "build":
                    build(connection, options)
                case "activate":
                    activate(connection, options.version, keep_old=options.keep_old)
                    say(f"version {options.version} is active")
                case "retire":
                    retire(connection, options.version)
                    say(f"version {options.version} is retired")
                case "drop":
                    drop_version(connection, options.version)
                    say(f"version {options.version} is gone")
                case "list":
                    show_versions(connection)
        except IndexVersionError as error:
            sys.exit(f"error: {error}")


if __name__ == "__main__":
    main()
