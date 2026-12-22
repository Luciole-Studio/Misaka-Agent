"""File selection rules shared by local clients and the material importer."""

import re
import unicodedata

MAX_BYTES = 32 * 1024 * 1024
PAGE_BATCH = 32
_FORMATS = {".pdf": "pdf", ".md": "md", ".markdown": "md", ".txt": "txt"}


def safe_filename(name: str) -> bool:
    return bool(
        name
        and name == name.strip(" .")
        and not any(unicodedata.category(ch)[0] == "C" or ch in '\\/:*?"<>|' for ch in name)
        and len(name.encode("utf-8")) <= 180
        and not re.fullmatch(
            r"(?i:con|prn|aux|nul|conin\$|conout\$|com[1-9¹²³]|lpt[1-9¹²³])", name.split(".")[0].strip()
        )
    )
