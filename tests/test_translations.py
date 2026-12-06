"""Translations stay in step with strings.json."""

from __future__ import annotations

import json
from pathlib import Path
import re
from typing import Any

import pytest

COMPONENT = Path(__file__).parent.parent / "custom_components" / "u_prox"
PLACEHOLDER = re.compile(r"\{(\w+)\}")


def _flatten(data: dict[str, Any], prefix: str = "") -> dict[str, str]:
    result: dict[str, str] = {}
    for key, value in data.items():
        if isinstance(value, dict):
            result.update(_flatten(value, f"{prefix}{key}."))
        else:
            result[prefix + key] = value
    return result


def _load(path: Path) -> dict[str, str]:
    return _flatten(json.loads(path.read_text(encoding="utf-8")))


def test_english_is_strings_json() -> None:
    assert _load(COMPONENT / "translations" / "en.json") == _load(COMPONENT / "strings.json")


@pytest.mark.parametrize("language", ["uk"])
def test_translation_complete(language: str) -> None:
    source = _load(COMPONENT / "strings.json")
    translated = _load(COMPONENT / "translations" / f"{language}.json")
    assert set(translated) == set(source)
    for key, text in source.items():
        assert set(PLACEHOLDER.findall(translated[key])) == set(PLACEHOLDER.findall(text)), key
        assert translated[key].strip(), key
