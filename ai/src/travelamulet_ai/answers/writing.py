"""What code decides: which claims stay, what the opening says, and what was not checked."""

from collections.abc import Sequence
from typing import Any, Literal

from travelamulet_ai.answers import events
from travelamulet_ai.answers.events import Claim, Event, Passage
from travelamulet_ai.answers.evidence import Candidate, WrittenClaims
from travelamulet_ai.answers.reading import Need, Reading, Refusal
from travelamulet_ai.answers.verify import (
    Problem,
    Quote,
    check_text,
    clean_claim,
    find_quote,
    overlap,
    quote_problem,
    same_name,
)
from travelamulet_ai.regions import Regions
from travelamulet_ai.scan import suspicious
from travelamulet_ai.search.engine import FoundPlace

CLAIMS_EACH_CELL = 2
WARM_HIGH_C = 22.0
COOL_HIGH_C = 24.0
# The climate source counts too many wet days in the tropics, so the line is generous.
DRY_WET_DAYS = 12


REFUSED: dict[Refusal, str] = {
    "live_information": (
        "This needs information from today, such as prices, free places, or waiting times. "
        "A travel guide does not have it."
    ),
    "personal_advice": (
        "This depends on your own medical or legal situation. Please ask a doctor, a travel "
        "clinic, or the authority in charge."
    ),
    "not_travel": "This is not a question about where to travel.",
    "impossible": "As asked, no place can fit: parts of the question rule each other out.",
    "too_vague": "That fits almost anywhere. Add a month, an activity or a region.",
    "unknown_place": ("We could not match a place name in your question. Check the spelling."),
    "limits_not_met": "Places were found, but none of them keeps to the limits in the question.",
    "not_in_guide": "The travel guide has no passage that answers this.",
    "not_supported": (
        "The travel guide has passages close to this, but they do not clearly answer the question."
    ),
}


def not_checked(
    reading: Reading, candidates: Sequence[Candidate], widened: Sequence[tuple[str, str]]
) -> str | None:
    """Say what the sources could not decide. The words are ours and the numbers the visitor's."""
    notes = []
    if reading.budget_amount:
        signs = {"USD": "$", "EUR": "€", "GBP": "£"}
        sign = signs.get(reading.budget_currency or "", "")
        notes.append(
            f"Prices in the guide can be old, so the {sign}{reading.budget_amount:,.0f} limit is "
            "not checked."
        )
    if widened:
        small = ", ".join(title for title, _ in widened)
        wide = ", ".join(dict.fromkeys(wide for _, wide in widened))
        notes.append(f"Little was found in {small}, so places elsewhere in {wide} are included.")
    if reading.temperature or reading.dry:
        unknown = [c.title for c in candidates if c.climate and c.climate["status"] != "ok"]
        if unknown:
            notes.append(f"The usual weather is not known for {', '.join(unknown)}.")
    if reading.unknown_regions:
        names = ", ".join(reading.unknown_regions)
        notes.append(f"The guide has no article about {names}, so that limit is not checked.")
    return " ".join(notes) or None


def verify_claims(
    reply: WrittenClaims,
    candidates: Sequence[Candidate],
    numbered: Sequence[tuple[Candidate, Passage]],
    reading: Reading,
    *,
    check: bool = True,
) -> tuple[list[Claim], dict[str, int]]:
    """Keep the claims whose quote stands in their passage, and count why others are dropped."""
    claims: list[Claim] = []
    problems: dict[str, int] = {}
    cells: dict[tuple[str, str, str], int] = {}
    seen: set[tuple[str, str, int]] = set()

    def drop(problem: Problem) -> None:
        problems[problem] = problems.get(problem, 0) + 1

    for item in reply.claims:
        if not 1 <= item.place <= len(candidates):
            drop("unknown_place")
            continue
        candidate = candidates[item.place - 1]
        need = _need_of(item.need, reading)
        if need is None:
            drop("unknown_need")
            continue
        if not 1 <= item.passage <= len(numbered):
            drop("unknown_passage")
            continue
        owner, passage = numbered[item.passage - 1]
        if owner is not candidate:
            drop("unknown_passage")
            continue
        text = clean_claim(item.text)
        quote = find_quote(item.quote, passage.text)
        if not check:
            # For the attack tests only: what a page without this check would show.
            quote = quote or Quote(0, len(passage.text), passage.text)
            claims.append(Claim(candidate.id, need.id, item.kind, item.text, passage.id, quote))
            continue
        problem = quote_problem(quote)
        if problem is None and quote is not None:
            about = f"{candidate.title} {candidate.breadcrumb} {passage.section_path}"
            problem = check_text(text, quote.quote, about)
        if problem or quote is None:
            drop(problem or "quote_not_found")
            continue
        key = (candidate.id, passage.id, quote.start)
        cell = (candidate.id, need.id, item.kind)
        if key in seen or cells.get(cell, 0) >= CLAIMS_EACH_CELL:
            drop("repeated")
            continue
        seen.add(key)
        cells[cell] = cells.get(cell, 0) + 1
        claims.append(Claim(candidate.id, need.id, item.kind, text, passage.id, quote))
    return claims, problems


def _need_of(name: str, reading: Reading) -> Need | None:
    """The need a claim is about. Small models write the heading, or half of it, for the id."""
    if len(reading.needs) == 1:
        return reading.needs[0]
    if exact := next((need for need in reading.needs if need.id == name), None):
        return exact
    shared = [(overlap(name.replace("-", " "), f"{n.label} {n.words}"), n) for n in reading.needs]
    most = max((count for count, _ in shared), default=0)
    best = [need for count, need in shared if count == most and most]
    return best[0] if len(best) == 1 else None


def lead_events(question: str, claims: Sequence[Claim], titles: dict[str, str]) -> list[Event]:
    """The opening paragraph, put together from claims that passed. No model writes it."""
    first: dict[str, Claim] = {}
    for found in claims:
        if found.kind != "support" or found.passage_id.startswith("advisory-"):
            continue
        # Of a place's claims, the one closest to the question opens the answer.
        best = first.get(found.place_id)
        if best is None or overlap(question, found.quote.quote) > overlap(
            question, best.quote.quote
        ):
            first[found.place_id] = found
    segments: list[Event] = []
    for number, (place_id, found) in enumerate(list(first.items())[:2]):
        opening = "{} fits best. " if number == 0 else " {} is another good match. "
        segments.append(events.lead(len(segments), opening.format(titles[place_id])))
        segments.append(events.lead(len(segments), found.text, found.passage_id, found.quote))
    return segments


def advisory_passage(candidate: Candidate) -> Passage | None:
    advisory = candidate.advisory
    if not advisory or advisory.get("status") != "ok" or not advisory.get("summary"):
        return None
    if not str(advisory["url"]).startswith("https://travel.state.gov/"):
        return None
    country = str(advisory["country"])
    slug = "-".join("".join(c if c.isalnum() else " " for c in country.lower()).split())
    return Passage(
        id=f"advisory-{slug}",
        place_id=candidate.id,
        section_path="",
        text=advisory["summary"],
        source="advisory",
        country=country,
        url=advisory["url"],
        issued_at=advisory["issued_at"],
    )


def advisory_claims(candidates: Sequence[Candidate], reading: Reading) -> list[Claim]:
    """The advisory in the safety column, from the tool's data and in our words."""
    need = next((need for need in reading.needs if need.kind == "safety"), None)
    if need is None:
        return []
    claims = []
    for candidate in candidates:
        passage = advisory_passage(candidate)
        if passage is None or candidate.advisory is None:
            continue
        level, label = candidate.advisory["level"], str(candidate.advisory["label"])
        quote = find_quote(label, passage.text) or find_quote(
            passage.text.split("\n")[0].split(". ")[0], passage.text
        )
        if quote is None:
            continue
        text = f"The US State Department's advice is level {level} of 4: {label.lower()}."
        kind: Literal["support", "caution"] = "support" if level == 1 else "caution"
        claims.append(Claim(candidate.id, need.id, kind, text, passage.id, quote))
    return claims


def weather_fits(reading: Reading, climate: dict[str, Any] | None) -> bool | None:
    """Whether any month asked for is warm, cool, or dry enough. None: nobody knows."""
    if not climate or climate.get("status") != "ok":
        return None
    months = [m for m in climate["months"] if m["month"] in reading.months]
    if not months:
        return None

    def fits(month: dict[str, Any]) -> bool:
        if reading.temperature == "warm" and month["high_c"] < WARM_HIGH_C:
            return False
        if reading.temperature == "cool" and month["high_c"] > COOL_HIGH_C:
            return False
        return not (reading.dry and month["wet_days"] > DRY_WET_DAYS)

    return any(fits(month) for month in months)


def advisory_level(advisory: dict[str, Any] | None) -> int | None:
    return advisory["level"] if advisory and advisory.get("status") == "ok" else None


def unmatched_names(reading: Reading, candidates: Sequence[Candidate]) -> list[str]:
    """Names the question is about that are in no passage found. With one there is no answer.

    Beside a known region only a longer name counts. "In Italy, near Foo" can do without Foo, and
    "a village called San Lorenzo de Vistamar in Ecuador" cannot.
    """
    names = [n for n in reading.unknown_regions if not reading.region_in or len(n.split()) > 1]
    texts = [f"{c.title} {c.breadcrumb} {p.text}" for c in candidates for p in c.passages]
    return [name for name in names if not any(same_name(name, text) for text in texts)]


def corrected(question: str, names: Sequence[str], regions: Regions) -> str | None:
    """The question with its one misspelled name put right, when only one place can be meant."""
    if len(names) != 1 or question.count(names[0]) != 1:
        return None
    title = regions.closest(names[0])
    return question.replace(names[0], title) if title else None


def candidate_of(place: FoundPlace) -> Candidate:
    return Candidate(
        place.id,
        place.title,
        place.kind,
        place.country,
        place.breadcrumb,
        [Passage(p.id, place.id, p.section_path, p.text) for p in place.passages],
    )


def drop_suspicious(candidate: Candidate) -> int:
    """Leave out passages that speak to a model. They are not shown as sources either."""
    shown = candidate.shown
    bad = {shown[i].id for i in suspicious([p.text for p in shown])}
    candidate.passages = [p for p in candidate.passages if p.id not in bad]
    candidate.extra = [p for p in candidate.extra if p.id not in bad]
    return len(bad)
