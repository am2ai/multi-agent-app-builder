"""Validate generated text files and package them without writing or executing them."""

import io
import json
import re
import unicodedata
import zipfile


MAX_SOURCE_FILES = 20
MAX_SOURCE_BYTES = 256 * 1024
_JSON_BLOCK = re.compile(r"^[ \t]*\x60{3}json[ \t]*\r?\n(.*?)^[ \t]*\x60{3}[ \t]*\r?$", re.I | re.S | re.M)
_DEVICE_NAME = re.compile(r"(?:con|prn|aux|nul|conin\$|conout\$|com[1-9¹²³]|lpt[1-9¹²³])(?:\..*)?", re.I)


def validate_source_files(files: dict[str, str]) -> dict[str, str]:
    """Return a validated copy using paths portable to Windows and Unix ZIP tools."""
    if not isinstance(files, dict) or not 2 <= len(files) <= MAX_SOURCE_FILES:
        raise ValueError(f"A source bundle needs 2 to {MAX_SOURCE_FILES} text files.")
    names = set()
    total = 0
    for path, content in files.items():
        if not isinstance(path, str) or not path or len(path) > 240:
            raise ValueError("Source filenames must be nonempty relative paths of at most 240 characters.")
        if any(char in '\\:<>"|?*' or unicodedata.category(char) in {"Cc", "Cf", "Cs"} for char in path):
            raise ValueError("Source filenames contain unsupported characters.")
        parts = path.split("/")
        if any(part in {"", ".", ".."} or part.endswith((".", " "))
               or part.casefold() in {".git", ".hg", ".svn"}
               or _DEVICE_NAME.fullmatch(part) for part in parts):
            raise ValueError("Source filenames must use safe relative paths without device names or repository metadata.")
        normalized = path.casefold()
        if normalized in names:
            raise ValueError("Source filenames must be unique, including letter case.")
        names.add(normalized)
        if not isinstance(content, str) or "\x00" in content:
            raise ValueError("Source files must contain UTF-8 text without NUL bytes.")
        try:
            total += len(content.encode("utf-8"))
        except UnicodeEncodeError:
            raise ValueError("Source files must contain valid UTF-8 text.") from None
        if total > MAX_SOURCE_BYTES:
            raise ValueError("Source files must total no more than 256 KiB.")
    for name in names:
        parts = name.split("/")
        if any("/".join(parts[:index]) in names for index in range(1, len(parts))):
            raise ValueError("A source filename cannot also be another file's directory.")
    if not files.get("README.md", "").strip():
        raise ValueError("A source bundle needs a nonempty README.md with setup and run instructions.")
    if not any(content.strip() for path, content in files.items() if path != "README.md"):
        raise ValueError("A source bundle needs at least one nonempty source file besides README.md.")
    return dict(files)


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("The source manifest contains duplicate JSON fields.")
        result[key] = value
    return result


def parse_source(content: str) -> dict[str, str]:
    """Read one fenced JSON manifest; generated filenames never become local paths."""
    blocks = _JSON_BLOCK.findall(content) if isinstance(content, str) else []
    if len(blocks) != 1:
        raise ValueError("Return exactly one fenced JSON source manifest.")
    try:
        manifest = json.loads(blocks[0], object_pairs_hook=_unique_object)
    except (json.JSONDecodeError, RecursionError):
        raise ValueError("The source manifest must be valid JSON.") from None
    if not isinstance(manifest, dict) or set(manifest) != {"files"} or not isinstance(manifest["files"], list):
        raise ValueError("The source manifest must contain a files array.")
    if not 2 <= len(manifest["files"]) <= MAX_SOURCE_FILES:
        raise ValueError(f"A source bundle needs 2 to {MAX_SOURCE_FILES} text files.")
    files = {}
    for entry in manifest["files"]:
        if not isinstance(entry, dict) or set(entry) != {"path", "content"} or not isinstance(entry["path"], str):
            raise ValueError("Each source entry needs a text path and content.")
        if entry["path"] in files:
            raise ValueError("Source filenames must be unique.")
        files[entry["path"]] = entry["content"]
    return validate_source_files(files)


def source_zip(files: dict[str, str]) -> bytes:
    """Build a deterministic archive entirely in memory from validated text files."""
    validated = validate_source_files(files)
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for path, content in sorted(validated.items()):
            info = zipfile.ZipInfo(path, date_time=(1980, 1, 1, 0, 0, 0))
            info.create_system = 3
            info.external_attr = 0o100644 << 16
            info.compress_type = zipfile.ZIP_DEFLATED
            archive.writestr(info, content.encode("utf-8"))
    return buffer.getvalue()
