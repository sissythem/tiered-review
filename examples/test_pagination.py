from examples.pagination import page, page_count


def test_page_returns_a_list():
    result = page(["a", "b", "c"], 1, size=2)

    assert isinstance(result, list)


def test_page_count_is_an_int():
    assert isinstance(page_count(["a", "b", "c"], size=2), int)
