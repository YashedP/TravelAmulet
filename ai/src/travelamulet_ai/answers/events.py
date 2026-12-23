"""The events of `POST /v1/answers`. docs/internal-api.md is the contract."""

import json
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Literal

from travelamulet_ai.answers.reading import Need, Phrase, Refusal
from travelamulet_ai.answers.verify import Quote

type Reason = Literal["model_unavailable", "daily_limit"]
type FailureCode = Literal["search_unavailable", "timeout", "internal"]

KEEP_ALIVE = ": keep-alive\n\n"


@dataclass(frozen=True, slots=True)
class Event:
    name: Literal["start", "places", "lead", "claim", "mode", "done", "error"]
    data: Mapping[str, Any]

    def encode(self) -> str:
        # JSON escapes line breaks, so the data is always one line.
        return f"event: {self.name}\ndata: {json.dumps(self.data, ensure_ascii=False)}\n\n"


@dataclass(frozen=True, slots=True)
class Fallback:
    """Why there is no written text. `reason` is null when the visitor's own number is used up."""

    reason: Reason | None = "model_unavailable"
    resets_at: datetime | None = None

    def data(self) -> dict[str, Any]:
        return {
            "mode": "search_only",
            "reason": self.reason,
            "resets_at": self.resets_at.isoformat() if self.resets_at else None,
        }


@dataclass(frozen=True, slots=True)
class Versions:
    prompt_version: str | None
    model: str | None
    index_version: int | None = None


@dataclass(frozen=True, slots=True)
class Passage:
    id: str
    place_id: str
    section_path: str
    text: str
    source: Literal["wikivoyage", "advisory"] = "wikivoyage"
    country: str | None = None
    url: str | None = None
    issued_at: str | None = None

    def data(self) -> dict[str, Any]:
        shown: dict[str, Any] = {
            "id": self.id,
            "source": self.source,
            "place_id": self.place_id,
            "section_path": self.section_path,
            "text": self.text,
        }
        if self.source == "advisory":
            shown |= {"country": self.country, "url": self.url, "issued_at": self.issued_at}
        return shown


@dataclass(frozen=True, slots=True)
class Claim:
    place_id: str
    need_id: str
    kind: Literal["support", "caution"]
    text: str
    passage_id: str
    quote: Quote


def cite(passage_id: str, quote: Quote) -> dict[str, Any]:
    return {
        "passage_id": passage_id,
        "start": quote.start,
        "end": quote.end,
        "quote": quote.quote,
    }


def start(
    fallback: Fallback | None,
    month: int | None,
    phrases: list[Phrase],
    needs: tuple[Need, ...],
) -> Event:
    mode = fallback.data() if fallback else {"mode": "written", "reason": None, "resets_at": None}
    return Event(
        "start",
        mode
        | {
            "month": month,
            "phrases": [{"text": p.text, "need_id": p.need_id} for p in phrases],
            "needs": [{"id": n.id, "label": n.label, "kind": n.kind} for n in needs],
        },
    )


def lead(index: int, text: str, passage_id: str | None = None, quote: Quote | None = None) -> Event:
    where = cite(passage_id, quote) if passage_id and quote else None
    return Event("lead", {"index": index, "text": text, "cite": where})


def claim(found: Claim) -> Event:
    return Event(
        "claim",
        {
            "place_id": found.place_id,
            "need_id": found.need_id,
            "kind": found.kind,
            "text": found.text,
            "cite": cite(found.passage_id, found.quote),
        },
    )


def done(
    outcome: Literal["answered", "no_information"],
    versions: Versions,
    not_checked: str | None = None,
    refusal: Refusal | None = None,
    places_with_claims: list[str] | None = None,
) -> Event:
    return Event(
        "done",
        {
            "outcome": outcome,
            "not_checked": not_checked,
            "versions": {
                "prompt_version": versions.prompt_version,
                "model": versions.model,
                "index_version": versions.index_version,
            },
            # Two fields the contract does not have yet. The other side ignores what it does not
            # know.
            "decline_reason": refusal,
            "places_with_claims": places_with_claims,
        },
    )


def error(code: FailureCode) -> Event:
    return Event("error", {"code": code})
