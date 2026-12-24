import pytest

from travelamulet_ai.wikivoyage.stubs import is_stub


@pytest.mark.parametrize(
    "text",
    [
        "See city articles for listings.",
        "See Districts for listings.",
        "Hotels:\nSee the Districts articles for more listings.",
        "Please see the individual destination articles for details.",
        "Refer to article on Hagerstown for details.",
        "See Russian phrasebook.",
        "See Seoul (Connect).",
        "See above",
        "See the districts articles for more listings. Also see Oahu for details on attractions "
        "outside of Honolulu.",
        "For lodging right in Jasper, please see the Jasper article.",
        '- See the listing for Trout Point Lodge in "Sleep".',
    ],
)
def test_a_pointer_is_a_stub(text: str) -> None:
    assert is_stub(text)


@pytest.mark.parametrize(
    "text",
    [
        "",
        "Hotels:",
        "See the warning on the Mali page for information on the security situation.",
        "See beaches and do related activities along the South China Sea coast.",
        "See the Districts articles for more listings. The night market is on Main Street.",
        "Most visitors arrive in Port Vila by plane or cruise ship, see that article for details.",
        "Check the park's website for opening hours.",
        "Go to the tourist office for a list of guides.",
        "See old Chinese complex in Lasem District of Rembang.",
        "Check nearby villages for restaurants: El Rocio, Almonte.",
        "Bring your own food.",
        "Hike.",
    ],
)
def test_a_passage_that_says_something_stays(text: str) -> None:
    assert not is_stub(text)
