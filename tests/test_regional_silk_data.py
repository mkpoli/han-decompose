"""Validate stored regional 糹/糸 component-environment variant data."""

from __future__ import annotations

import json
from pathlib import Path

DATA_PATH = Path(__file__).resolve().parents[1] / "data/component-variants/silk.json"


def test_regional_silk_variants_data() -> None:
    payload = json.loads(DATA_PATH.read_text(encoding="utf-8"))
    assert payload["format"] == "han-decompose/component-variants@1"
    assert payload["component"] == "糹"
    assert set(payload["environments"]) == {
        "left-radical/dots",
        "left-radical/straight",
        "standalone/small",
        "standalone/straight",
    }
    entries = payload["entries"]
    assert len(entries) == 20
    for entry in entries:
        assert entry["bottomForm"] in {"dots", "small", "straight"}
        assert entry["cutMethod"] in {"subpiece", "pieces_of"}
        if entry["cutMethod"] == "subpiece":
            assert entry["cutChord"] is not None
            assert len(entry["cutChord"]) == 2
        for key in ("radical", "upper", "lower"):
            assert entry["outlines"][key].startswith("M")
            assert entry["bounds"][key] is not None
