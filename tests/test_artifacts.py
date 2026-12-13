import io
import json
import stat
from zipfile import ZipFile

import pytest

from capstone.artifacts import MAX_SOURCE_BYTES, parse_source, source_zip, validate_source_files


FILES = {"README.md": "Run separately with Python: python src/main.py", "src/main.py": "print('Olá')\n"}


def manifest(files):
    return "```json\n" + json.dumps({"files": [
        {"path": path, "content": content} for path, content in files.items()
    ]}) + "\n```"


def test_manifest_and_zip_preserve_text_without_extraction():
    files = {**FILES, "src/__init__.py": ""}
    parsed = parse_source(manifest(files))
    assert parsed == files
    data = source_zip(parsed)
    assert data == source_zip(dict(reversed(list(files.items()))))
    with ZipFile(io.BytesIO(data)) as bundle:
        assert set(bundle.namelist()) == set(files)
        for entry in bundle.infolist():
            assert stat.S_ISREG(entry.external_attr >> 16)
            assert bundle.read(entry).decode("utf-8") == files[entry.filename]


@pytest.mark.parametrize("path", [
    "", "/main.py", "//server/main.py", "../main.py", "src/../../main.py", "./main.py",
    "src//main.py", "src/./main.py", "src/", "C:/main.py", "C:main.py", "src\\main.py",
    "src/main.py:stream", "src/file?.py", "src/<main>.py", 'src/"main.py', "src/*", "src/a|b",
    "src/main.py.", "src/main.py ", "NUL", "Con.py", "src/COM1.txt", "LPT9", "COM¹.py",
    "CONIN$", ".git/config", "src/.Hg/config", ".svn/entries", "src/\nmain.py",
    "src/\x00main.py", "src/\u202emain.py", "src/\ud800.py", "a" * 241,
])
def test_unsafe_paths_cannot_become_zip_entries(path):
    with pytest.raises(ValueError):
        source_zip({**FILES, path: "text"})


@pytest.mark.parametrize("extra", [
    {"SRC/MAIN.PY": "duplicate"}, {"src": "file and directory"},
    {"SRC": "case-insensitive parent"}, {"README.md/child": "parent is file"},
])
def test_duplicate_and_conflicting_paths_are_rejected(extra):
    with pytest.raises(ValueError):
        parse_source(manifest({**FILES, **extra}))


@pytest.mark.parametrize("files", [
    {"main.py": "print(1)"}, {"readme.md": "run", "main.py": "print(1)"},
    {"README.md": " \n", "main.py": "print(1)"}, {"README.md": "run", "main.py": " \t"},
    {**FILES, "binary.dat": "\x00"}, {**FILES, "invalid.txt": "\ud800"},
    {**FILES, "number.txt": 123},
])
def test_readme_source_and_utf8_text_are_required(files):
    with pytest.raises(ValueError):
        parse_source(manifest(files))


def test_file_count_and_utf8_byte_limits():
    twenty = {**FILES, **{f"file-{index}.txt": "text" for index in range(18)}}
    assert validate_source_files(twenty) == twenty
    with pytest.raises(ValueError):
        validate_source_files({**twenty, "extra.txt": "text"})
    at_limit = {"README.md": "r", "main.py": "a" * (MAX_SOURCE_BYTES - 1)}
    assert validate_source_files(at_limit) == at_limit
    with pytest.raises(ValueError):
        validate_source_files({**at_limit, "main.py": at_limit["main.py"][:-1] + "é"})


@pytest.mark.parametrize("response", [
    "not a manifest", "```json\n{}", "```json\n{\n```", "```json\n[]\n```",
    "```json\n{\"files\":{}}\n```", "```json\n{\"files\":[],\"files\":[]}\n```",
    "```json\n{\"files\":[{\"path\":\"README.md\",\"content\":\"run\"},"
    "{\"path\":\"README.md\",\"content\":\"duplicate\"}]}\n```",
    manifest(FILES) + "\n" + manifest(FILES),
])
def test_malformed_and_ambiguous_manifests_are_rejected(response):
    with pytest.raises(ValueError):
        parse_source(response)
