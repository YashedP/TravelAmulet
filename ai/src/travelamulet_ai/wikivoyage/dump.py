"""Stream pages out of a MediaWiki XML dump."""

import bz2
import xml.etree.ElementTree as ET
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path


@dataclass(frozen=True, slots=True)
class Page:
    page_id: int
    title: str
    namespace: int
    redirect: str | None
    revision_id: int
    revised_at: datetime
    model: str
    text: str


def read_pages(path: Path) -> Iterator[Page]:
    """Yield every page of a .xml or .xml.bz2 dump, holding one in memory at a time."""
    with bz2.open(path) if path.suffix == ".bz2" else path.open("rb") as stream:
        # The dump is untrusted. Expat loads nothing from outside the file and limits how far
        # entities may expand.
        events = ET.iterparse(stream, events=("start", "end"))  # noqa: S314
        _, root = next(events)
        for event, element in events:
            if event == "end" and element.tag.endswith("}page"):
                yield _page(element)
                root.clear()


def _page(element: ET.Element) -> Page:
    schema = element.tag.removesuffix("page")

    def text(node: ET.Element, name: str) -> str:
        return node.findtext(schema + name) or ""

    redirect = element.find(schema + "redirect")
    revision = element.find(schema + "revision")
    if revision is None:
        raise ValueError(f"page {text(element, 'id')} has no revision")
    return Page(
        page_id=int(text(element, "id")),
        title=text(element, "title"),
        namespace=int(text(element, "ns")),
        redirect=None if redirect is None else redirect.get("title"),
        revision_id=int(text(revision, "id")),
        revised_at=datetime.fromisoformat(text(revision, "timestamp")),
        model=text(revision, "model"),
        text=text(revision, "text"),
    )
