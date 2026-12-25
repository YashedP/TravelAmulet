"""A place's typical year from Open-Meteo's historical weather API.

https://open-meteo.com/en/docs/historical-weather-api. Free without a key for non-commercial use,
under CC BY 4.0: wherever the numbers are shown, Open-Meteo must be credited.
"""

import calendar
import math
from datetime import date
from typing import Any, Literal

import httpx2
from pydantic import BaseModel

# Five whole years. Longer would steady the averages a little and cost twice as much of the daily
# allowance; see docs/tools.md.
FIRST_YEAR, LAST_YEAR = 2021, 2025
# The World Meteorological Organization's threshold for a day with precipitation.
WET_DAY_MM = 1.0
MIN_SHARE_OF_DAYS = 0.95

VARIABLES = ("temperature_2m_max", "temperature_2m_min", "precipitation_sum")
_DAYS = (date(LAST_YEAR, 12, 31) - date(FIRST_YEAR, 1, 1)).days + 1
# Open-Meteo counts a request as (days / 14) x (variables / 10) calls.
CALLS_PER_PLACE = math.ceil(_DAYS / 14 * len(VARIABLES) / 10)

USER_AGENT = "travel-assistant/1.0"


class MonthMeans(BaseModel):
    high_c: float
    low_c: float
    wet_days: int


class SourceError(Exception):
    def __init__(
        self,
        reason: Literal["source_unavailable", "source_limit"],
        detail: str,
        *,
        whole_day: bool = False,
    ) -> None:
        super().__init__(detail)
        self.reason: Literal["source_unavailable", "source_limit"] = reason
        # The source gives nothing more until midnight UTC. Its other limits pass within the hour.
        self.whole_day = whole_day


async def fetch_year(
    http: httpx2.AsyncClient, url: str, latitude: float, longitude: float
) -> list[MonthMeans]:
    """Return the twelve months, or raise SourceError."""
    try:
        response = await http.get(
            url,
            params={
                "latitude": round(latitude, 4),
                "longitude": round(longitude, 4),
                "start_date": f"{FIRST_YEAR}-01-01",
                "end_date": f"{LAST_YEAR}-12-31",
                "daily": ",".join(VARIABLES),
                "timezone": "auto",  # Days of the place, not of Greenwich.
            },
        )
        if response.status_code == 429:
            # "Daily API request limit exceeded. Please try again tomorrow."
            raise SourceError(
                "source_limit",
                "Open-Meteo's limit is reached",
                whole_day="daily api request limit" in response.text.lower(),
            )
        if response.status_code != 200:
            raise SourceError("source_unavailable", f"Open-Meteo answered {response.status_code}")
        body = response.json()
    except (httpx2.HTTPError, ValueError) as error:
        raise SourceError("source_unavailable", type(error).__name__) from error
    return summarize(body)


def summarize(body: Any) -> list[MonthMeans]:
    """Average daily values into twelve months. Raises SourceError when they do not cover the
    years, so a gap never turns into a number."""
    try:
        units = body["daily_units"]
        if [units[name] for name in VARIABLES] != ["°C", "°C", "mm"]:
            raise SourceError("source_unavailable", "Open-Meteo changed its units")
        daily = body["daily"]
        days = list(
            zip(daily["time"], *(daily[name] for name in VARIABLES), strict=True)
        )  # Unequal columns raise ValueError.
        months: dict[int, list[tuple[float, float, float]]] = {m: [] for m in range(1, 13)}
        for day, high, low, precipitation in days:
            when = date.fromisoformat(day)
            if FIRST_YEAR <= when.year <= LAST_YEAR and None not in (high, low, precipitation):
                months[when.month].append((float(high), float(low), float(precipitation)))
    except (KeyError, TypeError, ValueError) as error:
        raise SourceError("source_unavailable", "Open-Meteo's reply has another form") from error

    years = range(FIRST_YEAR, LAST_YEAR + 1)
    result = []
    for month, values in months.items():
        expected = sum(calendar.monthrange(year, month)[1] for year in years)
        if len(values) < expected * MIN_SHARE_OF_DAYS:
            raise SourceError("source_unavailable", f"Open-Meteo has gaps in month {month}")
        highs, lows, precipitation = zip(*values, strict=True)
        wet_share = sum(mm >= WET_DAY_MM for mm in precipitation) / len(values)
        means = MonthMeans(
            high_c=round(sum(highs) / len(values), 1),
            low_c=round(sum(lows) / len(values), 1),
            wet_days=round(wet_share * expected / len(years)),
        )
        if not -90 < means.low_c <= means.high_c < 65:
            raise SourceError("source_unavailable", "Open-Meteo's temperatures are impossible")
        result.append(means)
    return result
