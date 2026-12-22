"""Read one or more one-based source line ranges without broadening the cited span."""
import re

_SEGMENT = r"L([1-9]\d{0,8})(?:-L?([1-9]\d{0,8}))?"
_LINES = re.compile(r"#" + _SEGMENT + r"(?:," + _SEGMENT + r"){0,63}$")


def line_ranges(locator):
    match = _LINES.search(locator)
    if not match:
        return ()
    return tuple((int(a), int(b or a)) for a,b in re.findall(_SEGMENT, match[0]))


def split_lines(locator):
    spans = line_ranges(locator)
    return (locator.rsplit("#",1)[0], spans[0]) if spans else (locator, None)
