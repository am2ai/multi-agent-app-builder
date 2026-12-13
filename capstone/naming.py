"""Readable project labels and portable filenames, derived without model calls."""

import re
import unicodedata


MAX_NAME_CHARS = 60


def _clean(value: str) -> str:
    if not isinstance(value, str):
        return ""
    visible = "".join(
        " " if char.isspace() else char
        for char in value if char.isspace() or unicodedata.category(char) not in {"Cc", "Cf", "Cs"}
    )
    return " ".join(unicodedata.normalize("NFC", visible).split())


def project_name(value: str, brief: str) -> str:
    name = _clean(value) or " ".join(_clean(brief).split()[:6]) or "My project"
    return name[:MAX_NAME_CHARS].rstrip()


def project_slug(name: str) -> str:
    ascii_name = unicodedata.normalize("NFKD", _clean(name)).encode("ascii", "ignore").decode("ascii")
    slug = re.sub(r"[^a-z0-9]+", "-", ascii_name.lower()).strip("-")[:MAX_NAME_CHARS].rstrip("-")
    if re.fullmatch(r"con|prn|aux|nul|com[1-9]|lpt[1-9]", slug):
        slug = f"project-{slug}"
    return slug or "project"
