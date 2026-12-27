import pytest

from misaka.utils.collation import localeCompare, localeSortKey


@pytest.mark.parametrize(
    ("composed", "decomposed"),
    [
        ("Café", "Cafe\u0301"),
        ("Åland", "A\u030aland"),
    ],
)
def test_collation_ignores_unicode_normalization_form(composed, decomposed):
    assert localeCompare(composed, decomposed) == 0
    assert localeSortKey(composed) == localeSortKey(decomposed)
