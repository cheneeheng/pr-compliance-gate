import pytest

from acme.paging import clamp_page, page_count


@pytest.mark.parametrize(("total", "pages"), [(0, 0), (1, 1), (25, 1), (26, 2)])
def test_page_count(total: int, pages: int) -> None:
    assert page_count(total, 25) == pages


@pytest.mark.parametrize(("page", "expected"), [(-3, 1), (2, 2), (9, 4)])
def test_clamp_page(page: int, expected: int) -> None:
    assert clamp_page(page, 4) == expected


def test_an_empty_list_has_page_one() -> None:
    assert clamp_page(5, 0) == 1
