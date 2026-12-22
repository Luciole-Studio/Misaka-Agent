"""Research inherits the session's tools; the driver owns ordinary Board mutations."""

from misaka.core.platform.vocabulary import DRIVER_OWNED_TOOLS


def research_tools(names):
    """Subtract workflow entry points without granting or reordering capabilities."""
    return tuple(name for name in dict.fromkeys(names) if name not in DRIVER_OWNED_TOOLS)


# The material has already been collected, checked and submitted. A candidate revision has
# one writer (its journal command) and cannot rewrite a card that has already settled.
REVIEW_READERS = frozenset({
    "read", "grep", "find", "ls", "doc_list", "doc_outline", "doc_read", "doc_find", "doc_verify",
    "doc_page_image", "misaka_research_view", "misaka_research_recall",
})


def review_readers(names):
    return tuple(name for name in research_tools(names) if name in REVIEW_READERS)
