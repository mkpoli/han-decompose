"""Tests for cross-corpus radical-codepoint synonyms in deal.CLASS_FORMS and sealie.CANON."""
from han_decompose.cutters.deal import CLASS_FORMS
from han_decompose.sealie.cutter import CANON


def test_deal_class_forms_include_cross_corpus_radical_synonyms() -> None:
    assert "𥫗" in CLASS_FORMS["竹"] and "⺮" in CLASS_FORMS["竹"]
    assert "⻖" in CLASS_FORMS["阜"] and "⻏" in CLASS_FORMS["邑"]
    assert "⻖" in CLASS_FORMS["阝"] and "⻏" in CLASS_FORMS["阝"]
    assert "⺼" in CLASS_FORMS["月"] and "月" in CLASS_FORMS["肉"]
    assert "⺲" in CLASS_FORMS["罒"] and "⺫" in CLASS_FORMS["罒"]
    assert "⻠" in CLASS_FORMS["食"] and "⺰" in CLASS_FORMS["糸"]
    assert "⺇" in CLASS_FORMS["几"] and "𠘨" in CLASS_FORMS["几"]
    assert "⻌" in CLASS_FORMS["辶"] and "⺜" in CLASS_FORMS["冃"]


def test_sealie_canon_maps_radical_supplement_codepoints() -> None:
    expected = {
        "⻏": "邑",
        "⺫": "网",
        "⻠": "食",
        "⺰": "糸",
        "⺇": "几",
        "𠘨": "几",
        "⺜": "冃",
    }
    for src, target in expected.items():
        assert CANON[src] == target
