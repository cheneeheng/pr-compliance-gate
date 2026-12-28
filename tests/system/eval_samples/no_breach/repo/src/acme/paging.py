"""Page arithmetic for lists."""


def page_count(total: int, size: int) -> int:
    return -(-total // size)


def clamp_page(page: int, pages: int) -> int:
    """The nearest page that exists. An empty list has page 1."""
    return max(1, min(page, pages))
