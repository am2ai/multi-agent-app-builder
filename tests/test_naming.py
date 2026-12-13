import re

import pytest

from capstone.naming import project_name, project_slug


def test_names_use_an_optional_label_or_a_short_brief_without_controls():
    assert project_name("  Café\nCalculator\u202e\x00 ", "Other brief") == "Café Calculator"
    assert project_name("", "Build a calculator that adds two numbers with decimals") == "Build a calculator that adds two"
    assert project_name("\x00", "\n") == "My project"
    assert len(project_name("x" * 100, "")) == 60


@pytest.mark.parametrize("name,expected", [
    ("Decimal Calculator", "decimal-calculator"), ("Café Calculator", "cafe-calculator"),
    ("../../My App\\test", "my-app-test"), ("C:/Somewhere\x00\u202e", "c-somewhere"),
    ("NUL", "project-nul"), ("Con", "project-con"), ("COM¹", "project-com1"),
    ("lpt9", "project-lpt9"), ("CON.txt", "con-txt"), ("", "project"),
    ("...", "project"), ("計算機", "project"), ("a" * 100, "a" * 60),
])
def test_download_names_are_safe_portable_stems(name, expected):
    result = project_slug(name)
    assert result == expected
    assert re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", result)
    assert len(result) <= 60
