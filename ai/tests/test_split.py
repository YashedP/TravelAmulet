from itertools import pairwise

from conftest import count_tokens

from travelamulet_ai.wikivoyage.article import build_article
from travelamulet_ai.wikivoyage.clean import Section, clean
from travelamulet_ai.wikivoyage.dump import Page
from travelamulet_ai.wikivoyage.places import Location
from travelamulet_ai.wikivoyage.split import MAX_TOKENS, MAX_WORDS, embedding_text, split


def sentences(count: int, start: int = 0) -> str:
    return " ".join(f"Sentence number {n} has six words." for n in range(start, start + count))


def test_passages_stay_within_their_section_and_size(pages: dict[str, Page]) -> None:
    for title in ("Djibouti", "Bauchi", "Amsterdam/Jordaan"):
        sections = clean(pages[title].text).sections
        top_level = {" > ".join(section.path[:1]) for section in sections}
        passages = split(sections, title, count_tokens)

        assert {p.section_path.split(" > ")[0] for p in passages} == top_level
        assert max(len(p.text.split()) for p in passages) <= MAX_WORDS
        assert max(p.token_count for p in passages) <= MAX_TOKENS
        everything = "".join(p.text for p in passages)
        for section in sections:
            for line in section.lines:
                assert line.split(". ")[0] in everything


def test_a_long_section_is_divided_evenly_with_an_overlap() -> None:
    passages = split([Section(("See",), [sentences(100)])], "X", count_tokens)

    assert [len(p.text.split()) for p in passages] == [198, 240, 234]
    for before, after in pairwise(passages):
        assert before.text.endswith(" ".join(after.text.split()[:36]))


def test_list_items_are_not_repeated() -> None:
    items = [f"- {n} {sentences(5)}" for n in range(20)]
    passages = split([Section(("Eat",), items)], "X", count_tokens)

    assert "\n".join(p.text for p in passages) == "\n".join(items)


def test_short_neighbours_share_a_passage_that_names_them() -> None:
    sections = [
        Section(("See", "Parks"), ["- Green Park."]),
        Section(("See", "Museums"), ["- Art Museum."]),
        Section(("Eat",), ["Plenty."]),
    ]
    passages = split(sections, "X", count_tokens)

    assert [(p.section_path, p.text) for p in passages] == [
        ("See", "Parks:\n- Green Park.\nMuseums:\n- Art Museum."),
        ("Eat", "Plenty."),
    ]


def test_a_heading_never_ends_a_passage() -> None:
    sections = [
        Section(("See", "A"), [sentences(22)]),
        Section(("See", "B"), [sentences(22, 50)]),
    ]
    passages = split(sections, "X", count_tokens)

    assert not any(p.text.endswith(":") for p in passages)
    assert all(f"number {n} " in "".join(p.text for p in passages) for n in (0, 21, 50, 71))


def test_text_without_spaces_fits_the_model() -> None:
    passages = split([Section((), ["漢" * 9000])], "X", count_tokens)

    assert max(p.token_count for p in passages) <= MAX_TOKENS
    assert sum(p.text.count("漢") for p in passages) == 9000


def test_unchanged_passages_keep_their_ids(pages: dict[str, Page]) -> None:
    page = pages["Bauchi"]
    at = Location(None, "Nigeria", "Africa > Nigeria > Bauchi")
    edited = Page(
        *(getattr(page, name) for name in Page.__slots__[:-1]), page.text + "\n==New==\nHi"
    )

    before = [p.id for p in build_article(page, at, count_tokens).passages]
    after = [p.id for p in build_article(edited, at, count_tokens).passages]
    moved = Location(None, "Nigeria", "Africa > Bauchi")

    assert len(set(before)) == len(before)
    assert after[:-1] == before
    assert not set(before) & {p.id for p in build_article(page, moved, count_tokens).passages}


def test_the_model_reads_where_a_passage_is_from() -> None:
    assert embedding_text("Greece > Kos", "See", "Text") == "Greece > Kos\nSee\nText"
    assert embedding_text("Greece > Kos", "", "Text") == "Greece > Kos\nText"
