"""Fill the stored climates and advisories: python -m travelamulet_ai.tools.backfill COMMAND

climate      read the climate of places that have none, slowly
advisories   read the State Department's feed; the scheduled job runs this

Both only report what they would do until you add --apply.
"""

import argparse
import asyncio
import sys
import time
from collections import Counter

from travelamulet_ai.daily_usage import connector
from travelamulet_ai.tools.advisory import NoPlacesError, RefreshError, refresh
from travelamulet_ai.tools.climate import ClimateTool, build_http
from travelamulet_ai.tools.open_meteo import CALLS_PER_PLACE
from travelamulet_ai.tools.settings import ToolSettings

# Open-Meteo's free limits are 600 calls a minute and 5,000 an hour. One place counts as 40.
HOURLY_CALLS = 4500
SECONDS_BETWEEN_PLACES = 3600 / (HOURLY_CALLS / CALLS_PER_PLACE)
MAX_FAILURES_IN_A_ROW = 5


async def backfill_climate(settings: ToolSettings, options: argparse.Namespace) -> int:
    connect = connector(settings.database_url.get_secret_value())
    async with connect() as connection:
        rows = await connection.execute(
            """SELECT p.id, p.title FROM places p
               WHERE (p.id = ANY(%(ids)s) OR (%(ids)s = '{}' AND p.kind = %(kind)s))
                 AND NOT EXISTS (SELECT 1 FROM place_climates c WHERE c.place_id = p.id)
               ORDER BY (SELECT count(*) FROM places q WHERE q.country = p.title) DESC, p.id
               LIMIT %(limit)s""",
            {"ids": options.place, "kind": options.kind, "limit": options.limit},
        )
        places = await rows.fetchall()
    calls = len(places) * CALLS_PER_PLACE
    hours = len(places) * options.seconds / 3600
    say(
        f"{len(places)} places without a climate: at most {calls:,} of Open-Meteo's 10,000 free "
        f"calls a day, about {hours:.1f} h"
    )
    if not options.apply:
        say("nothing was read or written: add --apply")
        return 0

    tool = ClimateTool(
        connect,
        build_http(settings.climate_timeout_seconds * 4),  # Nobody is waiting.
        settings.open_meteo_url,
        settings.open_meteo_daily_calls,
    )
    outcomes: Counter[str] = Counter()
    seconds: list[float] = []
    failures_in_a_row = 0
    try:
        for number, (place_id, title) in enumerate(places, start=1):
            started = time.monotonic()
            result = await tool.read(place_id)
            took = time.monotonic() - started
            outcomes[result.reason or "ok"] += 1
            if result.climate:
                at, january, july = result.climate.at, *result.climate.months[0:7:6]
                seconds.append(took)
                say(
                    f"{number}/{len(places)} {title} (at {at or title}): January "
                    f"{january.high_c}/{january.low_c}°C {january.wet_days} wet, July "
                    f"{july.high_c}/{july.low_c}°C {july.wet_days} wet, {took:.1f} s"
                )
            else:
                say(f"{number}/{len(places)} {title}: {result.reason}")
            if result.reason == "source_limit":
                say("stopped at the limit: run the same command again tomorrow")
                break
            broken = result.reason in ("source_unavailable", "storage_unavailable")
            failures_in_a_row = failures_in_a_row + 1 if broken else 0
            if failures_in_a_row == MAX_FAILURES_IN_A_ROW:
                say("stopped after repeated failures: run the same command again later")
                break
            if number < len(places) and result.reason != "no_location":
                await asyncio.sleep(options.seconds)
    finally:
        await tool.close()
    say(f"outcomes: {dict(outcomes)}")
    if seconds:
        seconds.sort()
        say(f"seconds per place: median {seconds[len(seconds) // 2]:.1f}, most {seconds[-1]:.1f}")
    return 0 if outcomes["ok"] + outcomes["no_location"] == len(places) else 1


async def refresh_advisories(settings: ToolSettings, options: argparse.Namespace) -> int:
    connect = connector(settings.database_url.get_secret_value())
    # The feed can take several seconds, and nobody is waiting.
    async with build_http(60) as http:
        try:
            result = await refresh(connect, http, settings.advisory_url, apply=options.apply)
        except NoPlacesError as error:
            say(f"nothing to do: {error}")
            return 0
        except RefreshError as error:
            say(f"FAILED, the stored advisories are unchanged: {error}")
            return 1
    matched = result.matched
    levels = Counter(entry.level for entry in matched.by_country.values())
    say(f"countries and territories with an advisory: {len(matched.by_country)}")
    say(f"by level: {dict(sorted(levels.items()))}")
    say(f"in the feed, but not matched: {matched.unknown_names or 'none'}")
    say(f"in the feed, but not readable: {matched.unreadable or 'none'}")
    say(f"in Wikivoyage, without an advisory: {result.countries_without or 'none'}")
    say(f"written: {result.written}" if options.apply else "nothing was written: add --apply")
    return 0


def say(line: str) -> None:
    sys.stdout.write(f"{line}\n")
    sys.stdout.flush()


def main() -> int:
    parser = argparse.ArgumentParser(
        prog="python -m travelamulet_ai.tools.backfill",
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    commands = parser.add_subparsers(dest="command", required=True)
    climate = commands.add_parser("climate")
    climate.add_argument("--kind", default="country", help="kind of place (default: %(default)s)")
    climate.add_argument("--place", action="append", default=[], help="one place id; repeatable")
    climate.add_argument("--limit", type=int, default=200, help="places (default: %(default)s)")
    climate.add_argument(
        "--seconds",
        type=float,
        default=SECONDS_BETWEEN_PLACES,
        help="pause between places (default: %(default).0f, for the hourly limit)",
    )
    advisories = commands.add_parser("advisories")
    for command in (climate, advisories):
        command.add_argument("--apply", action="store_true", help="read the source and store it")
    options = parser.parse_args()

    settings = ToolSettings()
    if not settings.database_url.get_secret_value():
        parser.error("DATABASE_URL is not set")
    run = backfill_climate if options.command == "climate" else refresh_advisories
    return asyncio.run(run(settings, options))


if __name__ == "__main__":
    sys.exit(main())
