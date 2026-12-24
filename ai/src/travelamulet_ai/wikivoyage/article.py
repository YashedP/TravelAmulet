"""From one page and its location to the rows search needs."""

import hashlib
import uuid
from collections import Counter
from dataclasses import dataclass
from datetime import datetime

from travelamulet_ai.scan import scan
from travelamulet_ai.wikivoyage.clean import clean
from travelamulet_ai.wikivoyage.dump import Page
from travelamulet_ai.wikivoyage.places import Location, place_id
from travelamulet_ai.wikivoyage.split import Passage, TokenCounter, embedding_text, split
from travelamulet_ai.wikivoyage.stubs import STUB, is_stub


@dataclass(frozen=True, slots=True)
class IdentifiedPassage:
    id: uuid.UUID
    content_hash: bytes
    passage: Passage
    flags: tuple[str, ...] = ()  # Why the scanner does not trust it.


@dataclass(frozen=True, slots=True)
class Article:
    place_id: str
    title: str
    breadcrumb: str
    revision_id: int
    revised_at: datetime
    latitude: float | None
    longitude: float | None
    passages: list[IdentifiedPassage]
    content_hash: bytes


def flags_of(text: str) -> tuple[str, ...]:
    """Why search has to leave a passage out, or nothing."""
    return scan(text) + ((STUB,) if is_stub(text) else ())


def build_article(page: Page, location: Location, count_tokens: TokenCounter) -> Article:
    cleaned = clean(page.text)
    passages = []
    seen: Counter[bytes] = Counter()
    for passage in split(cleaned.sections, location.breadcrumb, count_tokens):
        read_by_model = embedding_text(location.breadcrumb, passage.section_path, passage.text)
        content_hash = hashlib.sha256(read_by_model.encode()).digest()
        # An article can say the same thing twice, so the id also counts the repeats.
        name = f"{page.page_id}:{content_hash.hex()}:{seen[content_hash]}"
        seen[content_hash] += 1
        passage_id = uuid.UUID(bytes=hashlib.sha256(name.encode()).digest()[:16], version=5)
        passages.append(
            IdentifiedPassage(passage_id, content_hash, passage, flags_of(passage.text))
        )

    return Article(
        place_id=place_id(page.page_id),
        title=page.title,
        breadcrumb=location.breadcrumb,
        revision_id=page.revision_id,
        revised_at=page.revised_at,
        latitude=cleaned.latitude,
        longitude=cleaned.longitude,
        passages=passages,
        content_hash=hashlib.sha256(b"".join(p.id.bytes for p in passages)).digest(),
    )
