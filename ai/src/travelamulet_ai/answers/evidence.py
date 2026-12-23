"""What the model is shown, and the only shapes in which it can answer.

Passages come from pages that anyone can edit. So the calls that read them have no tools, get the
passages as numbered data, and can return numbers, column ids, and quotes. Nothing they return is
a link, a place, or a passage that this code did not hand out.
"""

from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any, Literal

from pydantic import BaseModel, Field

from travelamulet_ai.answers.events import Passage
from travelamulet_ai.answers.reading import MAX_NEEDS, Need, Reading

MAX_PLACES = 5
MAX_CLAIMS = 24


@dataclass(slots=True)
class Candidate:
    """A place that search found, and what is known about it."""

    id: str
    title: str
    kind: str
    country: str | None
    breadcrumb: str
    passages: list[Passage]
    climate: dict[str, Any] | None = None  # The tool's answer, whatever its status.
    advisory: dict[str, Any] | None = None
    # False when the climate or the advisory says that it does not keep to a limit.
    fits: bool = True
    extra: list[Passage] = field(default_factory=list)

    @property
    def shown(self) -> list[Passage]:
        return [*self.passages, *self.extra]


class Selection(BaseModel):
    """The structured reply of the model that chooses places."""

    thought: str = Field(
        max_length=500,
        description="One or two short sentences: which places have passages that answer the "
        "question, and whether any does",
    )
    answerable: bool = Field(
        description="False when no passage answers what is asked, or the question assumes "
        "something the passages contradict"
    )
    best: list[int] = Field(
        max_length=MAX_PLACES,
        description="Numbers of the places whose passages answer the question, best first",
    )


class WrittenClaim(BaseModel):
    place: int = Field(description="The place's number")
    need: str = Field(max_length=60, description="The id of the need")
    passage: int = Field(description="The number of a passage of that place")
    quote: str = Field(
        max_length=600, description="5 to 30 words in a row, copied exactly from that passage"
    )
    kind: Literal["support", "caution"] = Field(
        description="caution: a reason against the place, such as danger, cost, or a closed season"
    )
    text: str = Field(
        max_length=300, description="What the quote says about the need, in one plain sentence"
    )


class WrittenClaims(BaseModel):
    """The structured reply of the model that writes."""

    claims: list[WrittenClaim] = Field(max_length=MAX_CLAIMS)


def _escape(text: str) -> str:
    """Passages cannot close their own frame or open another one."""
    return text.replace("<", "‹").replace(">", "›")


def message_text(question: str, name: str, about: str, places: str) -> str:
    """What the choosing and the writing call read: the question, what matters, the passages."""
    return f"{question_text(question)}\n\n<{name}>\n{about}\n</{name}>\n\n{places}"


def question_text(question: str) -> str:
    return f"<question>\n{_escape(question)}\n</question>"


def limits_text(reading: Reading) -> str:
    """The limits as this service read them, in words."""
    lines = []
    if reading.months:
        lines.append(f"months: {', '.join(map(str, reading.months))}")
    if reading.region_in:
        lines.append(f"only in: {', '.join(reading.region_in)}")
    if reading.region_not_in:
        lines.append(f"not in: {', '.join(reading.region_not_in)}")
    if reading.budget_amount:
        lines.append(
            f"at most {reading.budget_amount:g} {reading.budget_currency} for each "
            f"{reading.budget_period}"
        )
    elif reading.budget_level:
        lines.append(f"budget: {reading.budget_level}")
    if reading.traveller:
        lines.append(f"traveller: {reading.traveller}")
    return "\n".join(lines) or "none"


def places_text(
    candidates: Sequence[Candidate],
    *,
    characters: int,
    each: int,
    framed: bool = True,
    numbers: bool = True,
) -> tuple[str, list[tuple[Candidate, Passage]]]:
    """The passages with their numbers, and what each number means."""
    blocks: list[str] = []
    numbered: list[tuple[Candidate, Passage]] = []
    for number, candidate in enumerate(candidates, 1):
        inside = []
        for passage in candidate.shown[:each]:
            numbered.append((candidate, passage))
            body = passage.text[:characters]
            section = passage.section_path or "Introduction"
            name = f' number="{len(numbered)}"' if numbers else ""
            if framed:
                inside.append(
                    f'<passage{name} section="{_attribute(section)}">\n{_escape(body)}\n</passage>'
                )
            else:
                inside.append(f"Passage {len(numbered) if numbers else ''} ({section}):\n{body}")
        name = f"{candidate.title} ({candidate.breadcrumb})"
        if framed:
            text = "\n".join(inside)
            blocks.append(f'<place number="{number}" name="{_attribute(name)}">\n{text}\n</place>')
        else:
            blocks.append("\n".join([f"Place {number}: {name}", *inside]))
    return "\n\n".join(blocks), numbered


def _attribute(text: str) -> str:
    return _escape(text).replace('"', "'").replace("\n", " ")


def needs_text(needs: Sequence[Need]) -> str:
    return "\n".join(
        f"- {need.id}: {_escape(need.words or need.label)}" for need in needs[:MAX_NEEDS]
    )
